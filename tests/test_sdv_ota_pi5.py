"""test_sdv_ota_pi5.py -- the Pi 5's OTA payload and the Orin's push of it (sdv/ota).

What it holds:
  * the payload (pi5_payload.py): a directory of payload.lst and the files it names, nothing else; payload.lst ASCII,
    LF only, its lines in the order sdv-pi5-payload/1, one fingerprint, zero or more vhal rows ascending, one or more
    file lines with names ascending ([A-Za-z0-9._-], no leading dot, no slash, no reserved name), one run line naming a
    listed file; the bounds (16 files, 1 MiB each, 64 KiB for the list); the companion digest the sha256 of
    payload.lst's bytes; `build` refuses an OUT that exists or lies inside the repo and writes nothing there; `check`
    re-reads a directory, every file's sha256 and no unlisted file;
  * the push (ota_pi5.py), first refusal wins: the Orin's own checks (the statement verifies by release.py under the
    test key the manifest pins, a release statement is refused, the payload's digest is one of its
    companions), may it run (the ota-armed marker and the vehicle parked through ota-lite's own gate, the sink idle: no
    running container labelled sdv.aaos.tap and no vhal_sink.py process), then the device: the inactive slot emptied and
    pushed, `verify` on the device with $(getprop ro.build.fingerprint), each printed row answering a get, `activate`,
    the marker reset and `ctl.restart`, confirmation within 60 s (the marker reads 1 and car_service answers a get of
    the first listed row) then `confirm`, otherwise `rollback` and a restart;
  * pi5-status.json of its own ({"image_id", "payload", "result"}); ota-lite's status file is never written;
  * no serial, address or fingerprint in any file the push writes or any line it prints;
  * the confirmation rule and the device checks: confirmation only when `trial` exists, the marker reads 1 and
    vendor.sdv.ota_slot names the pushed slot; the bridge's adb server running, a wired on-link route and no 5037
    listener at any address before any adb call, through vhal_orin's functions; the state lock; `previous` dropped
    before its slot is refilled; ota-lite's gate as a module function; the serial file.

Stand-ins only: a fake adb that logs every call and keeps a device's slots, links and properties; a fake docker (the
tap's `docker ps`, the adb server's container); a stub `ip`; /proc and /sys/class/net stand-ins; the speed source; a
fake clock. Keys and signatures are made in pytest's tmp dir with openssl, as the other
OTA tests make them, and the tests that sign skip, with the reason named, where openssl lacks Ed25519. The push tests need
POSIX paths (the manifest's path pattern) and skip on Windows. Every address, digest and fingerprint here is a
documentation or made-up value.

Does not demonstrate: anything on the Orin or the Pi 5, adb through the tool image, that `ctl.restart` works from adb
on that build, or any timing (60 s is a design bound).
"""
from __future__ import annotations

import ast
import contextlib
import datetime
import hashlib
import importlib
import importlib.util
import inspect
import io
import json
import marshal
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Tuple

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sdv_drivestate import databroker  # noqa: E402,F401

ROOT = Path(__file__).resolve().parents[1]
OTA_DIR = ROOT / "sdv" / "ota"
FIRST_SCRIPT = ROOT / "sdv" / "aaos" / "device" / "car_units_persist.sh"
README = OTA_DIR / "README.md"

SERIAL = "192.0.2.10:5555"
HOST = "192.0.2.10"
PREFIX = "sdvtest/aosp_rpi5_car/rpi5:"
FP = PREFIX + "15/TEST.991231.001/1:userdebug/test-keys"
ADB = "/opt/stand-in/orin-adb"
DOCKER = "/opt/stand-in/docker"
FPX = '"$(getprop ro.build.fingerprint)"'
VERIFIER = "/vendor/bin/sdv-ota-verify"
ROW1, ROW2 = "0x11400600", "0x1140050e"
ACCEPTED_Q = VERIFIER + " accepted"
# activate as the push sends it: the slot, the fingerprint and the Orin's time. The fakes take the time off and keep it, so
# a command is compared, hooked and failed by its text without it.
ACTIVATE = re.compile(r"(%s activate [ab] %s) ([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z)"
                      % (re.escape(VERIFIER), re.escape(FPX)))
PENDING_Q = "if [ -e /data/vendor/sdv-ota/pending ]; then echo pending; else echo none; fi"
IP = "/opt/stand-in/ip"
CURRENT_Q = "readlink /data/vendor/sdv-ota/current || echo none"
PREVIOUS_Q = "readlink /data/vendor/sdv-ota/previous || echo none"
PREVIOUS_DROP = "rm -f /data/vendor/sdv-ota/previous && sync"
TRIAL_Q = ("[ -e /data/vendor/sdv-ota/trial ] && getprop vendor.sdv.units_restored && getprop vendor.sdv.ota_slot")
SERVER_PS = ["ps", "-a", "--no-trunc", "--filter", "name=sdv-aaos-adb", "--format", "{{.ID}} {{.Names}} {{.State}}"]
SERVER_ID = "0123456789ab" * 4 + "0123456789abcdef"
ADB_IMAGE_ID = "sha256:" + "8" * 64                   # the stand-in pin of the adb image (adb_image.json's is unset)
SLOT_Q = "getprop vendor.sdv.ota_slot"
SLOT_RESET = "setprop vendor.sdv.ota_slot none"
STATE_READ = ["id -u", PENDING_Q, CURRENT_Q]              # what became of the pushed slot's trial
ROUTE = [{"dst": HOST, "dev": "eth0", "prefsrc": "192.0.2.20", "flags": [], "uid": 0, "cache": []}]


def _import(name: str) -> Any:
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    if str(OTA_DIR) not in sys.path:
        sys.path.insert(0, str(OTA_DIR))
    try:
        return importlib.import_module(name)
    finally:
        sys.dont_write_bytecode = saved


@pytest.fixture(scope="module")
def pl() -> Any:
    return _import("pi5_payload")


@pytest.fixture(scope="module")
def pi5() -> Any:
    return _import("ota_pi5")


@pytest.fixture(scope="module")
def rel() -> Any:
    return _import("release")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _openssl_missing() -> str:
    exe = shutil.which("openssl")
    if exe is None:
        return "openssl is not on PATH"
    ver = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout
    if not ver.startswith(b"OpenSSL 3."):
        return "this openssl is not OpenSSL 3 (Ed25519 with -rawin needs OpenSSL >= 3.0)"
    out = subprocess.run([exe, "list", "-public-key-algorithms"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    return "" if b"ED25519" in out.stdout.upper() else "this openssl lacks Ed25519"


MISSING = _openssl_missing()
needs_openssl = pytest.mark.skipif(bool(MISSING), reason="openssl Ed25519: " + (MISSING or "present"))
posix_only = pytest.mark.skipif(os.name != "posix", reason="the manifest's path pattern takes POSIX paths only")


def _keypair(d: Path, name: str) -> Tuple[Path, Path]:
    d.mkdir(parents=True, exist_ok=True)
    key, pub = d / (name + ".pem"), d / (name + ".pub.pem")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True, timeout=60)
    os.chmod(str(key), 0o600)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True, timeout=60)
    return key, pub


# --- the payload --------------------------------------------------------------------------------------------------------

def _lst(files: Sequence[Tuple[str, bytes]], run: str, vhal: Sequence[str] = (ROW1,), prefix: str = PREFIX) -> bytes:
    lines = ["sdv-pi5-payload/1", "fingerprint " + prefix] + ["vhal " + v for v in vhal]
    lines += ["file %s %s" % (_sha(data), name) for name, data in files] + ["run " + run]
    return ("\n".join(lines) + "\n").encode("ascii")


def _payload_dir(d: Path, files: Sequence[Tuple[str, bytes]], run: str, vhal: Sequence[str] = (ROW1,),
                 lst: Optional[bytes] = None) -> Path:
    d.mkdir(parents=True)
    for name, data in files:
        (d / name).write_bytes(data)
    (d / "payload.lst").write_bytes(lst if lst is not None else _lst(files, run, vhal))
    return d


FILES = [("a.sh", b"#!/system/bin/sh\necho a\n"), ("b.conf", b"x 1\n")]


def test_build_writes_the_list_and_the_files_and_prints_the_digest(pl, tmp_path, capsys):
    src = tmp_path / "src"
    src.mkdir()
    for name, data in FILES:
        (src / name).write_bytes(data)
    out = tmp_path / "out"
    rc = pl.main(["build", "--out", str(out), "--run", "a.sh", "--fingerprint", PREFIX, "--vhal", ROW2, "--vhal", ROW1,
                  str(src / "b.conf"), str(src / "a.sh")])
    assert rc == 0
    want = _lst(FILES, "a.sh", vhal=(ROW2, ROW1) if ROW2 < ROW1 else (ROW1, ROW2))
    assert (out / "payload.lst").read_bytes() == want
    assert sorted(p.name for p in out.iterdir()) == ["a.sh", "b.conf", "payload.lst"]
    for name, data in FILES:
        assert (out / name).read_bytes() == data
    assert capsys.readouterr().out == "sha256:%s\n" % _sha(want)
    assert pl.check(out)[0] == "sha256:" + _sha(want)


def test_the_first_payload_is_car_units_persist(pl, tmp_path):
    out = tmp_path / "out"
    digest = pl.build(out, [FIRST_SCRIPT], "car_units_persist.sh", PREFIX, [])
    lst = (out / "payload.lst").read_bytes()
    assert lst == _lst([("car_units_persist.sh", FIRST_SCRIPT.read_bytes())], "car_units_persist.sh", vhal=())
    assert digest == "sha256:" + _sha(lst)


@pytest.mark.parametrize("what", ["a directory", "a file", "an empty directory"])
def test_build_refuses_an_out_that_exists_and_leaves_it_as_it_was(pl, tmp_path, what):
    out = tmp_path / "out"
    if what == "a file":
        out.write_bytes(b"keep\n")
    else:
        out.mkdir()
        if what == "a directory":
            (out / "payload.lst").write_bytes(b"keep\n")
    src = tmp_path / "a.sh"
    src.write_bytes(FILES[0][1])
    # the refusal of its own, before any read of the inputs (mkdir's own refusal of an OUT that exists is a second guard)
    with pytest.raises(pl.PayloadRefused, match="^OUT exists: a payload directory is never written over$"):
        pl.build(out, [src], "a.sh", PREFIX, [])
    if what == "a file":
        assert out.read_bytes() == b"keep\n"
    elif what == "a directory":
        assert [p.name for p in out.iterdir()] == ["payload.lst"] and (out / "payload.lst").read_bytes() == b"keep\n"
    else:
        assert list(out.iterdir()) == []


def test_build_refuses_an_out_inside_the_repo(pl, tmp_path):
    src = tmp_path / "a.sh"
    src.write_bytes(FILES[0][1])
    out = ROOT / "sdv-ota-pi5-test-out-never-made"
    with pytest.raises(pl.PayloadRefused, match="inside the repo"):
        pl.build(out, [src], "a.sh", PREFIX, [])
    assert not os.path.lexists(str(out))


def test_build_refuses_two_files_of_one_name_and_a_run_not_listed(pl, tmp_path):
    (tmp_path / "x").mkdir()
    (tmp_path / "y").mkdir()
    (tmp_path / "x" / "a.sh").write_bytes(b"1\n")
    (tmp_path / "y" / "a.sh").write_bytes(b"2\n")
    with pytest.raises(pl.PayloadRefused):
        pl.build(tmp_path / "o1", [tmp_path / "x" / "a.sh", tmp_path / "y" / "a.sh"], "a.sh", PREFIX, [])
    with pytest.raises(pl.PayloadRefused):
        pl.build(tmp_path / "o2", [tmp_path / "x" / "a.sh"], "b.sh", PREFIX, [])
    assert not (tmp_path / "o1").exists() and not (tmp_path / "o2").exists()


def test_build_refuses_a_row_given_twice_and_makes_no_out(pl, tmp_path):
    """a repeated --vhal is refused, never deduplicated silently."""
    src = tmp_path / "a.sh"
    src.write_bytes(FILES[0][1])
    out = tmp_path / "out"
    with pytest.raises(pl.PayloadRefused, match="twice"):
        pl.build(out, [src], "a.sh", PREFIX, [ROW1, ROW1])
    assert not os.path.lexists(str(out))


def test_check_refuses_a_payload_directory_that_is_a_link(pl, tmp_path):
    """the directory itself may not be a link, whatever it holds."""
    if os.name != "posix":
        pytest.skip("symlinks: POSIX only")
    real = _payload_dir(tmp_path / "real", FILES, "a.sh")
    os.symlink(str(real), str(tmp_path / "link"))
    assert pl.check(real)[0].startswith("sha256:")
    with pytest.raises(pl.PayloadRefused, match="not a directory"):
        pl.check(tmp_path / "link")


def test_a_build_that_fails_after_the_directory_was_made_leaves_no_out(pl, tmp_path, monkeypatch):
    """the final check refuses (a file that is no longer as listed): OUT is removed again, files and all."""
    src = tmp_path / "a.sh"
    src.write_bytes(FILES[0][1])
    out = tmp_path / "out"
    seen: List[bool] = []

    def refuse(directory: Any) -> Any:
        seen.append(sorted(p.name for p in Path(directory).iterdir()) == ["a.sh", "payload.lst"])
        raise pl.PayloadRefused("a listed file's sha256 is not the list's")
    monkeypatch.setattr(pl, "check", refuse)
    with pytest.raises(pl.PayloadRefused, match="sha256"):
        pl.build(out, [src], "a.sh", PREFIX, [])
    assert seen == [True]
    assert not os.path.lexists(str(out))


def test_build_into_a_missing_parent_is_a_one_line_refusal(pl, tmp_path, capsys):
    """an OUT that cannot be made is refused (exit 1, one line), never a traceback."""
    src = tmp_path / "a.sh"
    src.write_bytes(FILES[0][1])
    out = tmp_path / "no-parent" / "out"
    assert pl.main(["build", "--out", str(out), "--run", "a.sh", "--fingerprint", PREFIX, str(src)]) == 1
    err = capsys.readouterr().err
    assert err.startswith("pi5_payload: refused: OUT cannot be made") and err.count("\n") == 1
    assert not (tmp_path / "no-parent").exists()


def _good() -> List[str]:
    return ["sdv-pi5-payload/1", "fingerprint " + PREFIX, "vhal " + ROW2, "vhal " + ROW1,
            "file %s a.sh" % _sha(FILES[0][1]), "file %s b.conf" % _sha(FILES[1][1]), "run a.sh"]


def _with(lines: List[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("ascii")


def _bad_lists() -> List[Any]:
    g = _good()
    h1, h2 = _sha(FILES[0][1]), _sha(FILES[1][1])
    return [
        pytest.param(_with([g[0], g[1], g[3], g[2]] + g[4:]), id="vhal-descending"),
        pytest.param(_with(g[:3] + [g[2]] + g[3:]), id="vhal-repeated"),
        pytest.param(_with(g[:4] + [g[5], g[4], g[6]]), id="file-names-descending"),
        pytest.param(_with([g[0], g[2], g[1]] + g[3:]), id="fingerprint-after-vhal"),
        pytest.param(_with(g[:4] + [g[6], g[4], g[5]]), id="run-before-file"),
        pytest.param(_with(g[1:]), id="no-header"),
        pytest.param(_with(["sdv-pi5-payload/2"] + g[1:]), id="other-header"),
        pytest.param(_with([g[0]] + g[2:]), id="no-fingerprint"),
        pytest.param(_with(g[:2] + g[1:]), id="two-fingerprints"),
        pytest.param(_with(g[:4] + g[6:]), id="no-file"),
        pytest.param(_with(g[:6]), id="no-run"),
        pytest.param(_with(g + ["run b.conf"]), id="two-runs"),
        pytest.param(_with(g[:6] + ["run c.sh"]), id="run-not-listed"),
        pytest.param(_with(g[:4] + ["file %s a/x.sh" % h1, g[5], "run a/x.sh"]), id="name-with-slash"),
        pytest.param(_with(g[:4] + ["file %s .a.sh" % h1, g[5], "run .a.sh"]), id="leading-dot"),
        pytest.param(_with(g[:4] + ["file %s a sh" % h1, g[5], g[6]]), id="name-with-space"),
        pytest.param(_with(g[:4] + ["file %s payload.lst" % h1, g[5], g[6]]), id="reserved-name"),
        pytest.param(_with(g[:4] + ["file %s statement.json" % h1, g[5], g[6]]), id="reserved-statement"),
        pytest.param(_with(g[:4] + ["file %s a.sh" % h1.upper(), g[5], g[6]]), id="hash-upper-case"),
        pytest.param(_with(g[:4] + ["file %s a.sh" % h1[:63], g[5], g[6]]), id="hash-short"),
        pytest.param(_with(g[:2] + ["vhal 0x1140050E"] + g[3:]), id="vhal-upper-case"),
        pytest.param(_with(g[:2] + ["vhal 0x140050e"] + g[3:]), id="vhal-seven-digits"),
        pytest.param(_with(["fingerprint "] + g[2:]), id="fingerprint-empty"),
        pytest.param(_with([g[0], "fingerprint a b"] + g[2:]), id="fingerprint-space"),
        pytest.param(_with(g)[:-1], id="no-final-lf"),
        pytest.param(_with(g).replace(b"\n", b"\r\n"), id="crlf"),
        pytest.param(_with(g[:2] + [""] + g[2:]), id="empty-line"),
        pytest.param(_with(g + ["extra"]), id="trailing-line"),
        pytest.param(_with(g[:4] + ["file %s  a.sh" % h1, g[5], g[6]]), id="two-spaces"),
        pytest.param(_with(g[:4] + ["file %s b.conf" % h2, "file %s b.conf" % h2, "run b.conf"]), id="file-repeated"),
        pytest.param(_with(g).replace(b"a.sh", b"\xe4.sh"), id="not-ascii"),
        pytest.param(_with(g[:4] + ["file %s %s" % (h1, "a" * 65), g[5], "run " + "a" * 65]), id="name-65-chars"),
        pytest.param(_with([g[0], "fingerprint " + "p" * 129] + g[2:]), id="prefix-129-chars"),
        pytest.param(_with(g[:4] + ["file %s statement.sig" % h1, g[5], g[6]]), id="reserved-signature"),
        pytest.param(_with(g[:4] + [""] + g[4:]), id="blank-before-files"),
        pytest.param(_with(g[:6] + [""] + g[6:]), id="blank-before-run"),
        pytest.param(_with(g[:6] + ["run A.sh"]), id="run-other-case"),
        # the four the Pi 5's verifier is held to as well (test_sdv_ota_pi5_device.py): one byte put in or changed
        pytest.param(_with(g) + b" ", id="a-space-after-the-final-lf"),
        pytest.param(_with([g[0], " " + g[1][1:]] + g[2:]), id="fingerprint-line-misnamed"),
        pytest.param(_with(g[:2] + ["vhal  " + ROW2[1:]] + g[3:]), id="vhal-space-for-its-0"),
        pytest.param(_with(g[:4] + ["file %s0a.sh" % h1, g[5], g[6]]), id="file-no-space-after-the-hash"),
    ]


@pytest.mark.parametrize("lst", _bad_lists())
def test_a_list_outside_the_format_is_refused(pl, lst):
    with pytest.raises(pl.PayloadRefused):
        pl.parse_list(lst)


def test_the_good_list_parses(pl):
    got = pl.parse_list(_with(_good()))
    assert got["fingerprint"] == PREFIX
    assert got["vhal"] == [ROW2, ROW1]
    assert got["files"] == [(_sha(FILES[0][1]), "a.sh"), (_sha(FILES[1][1]), "b.conf")]
    assert got["run"] == "a.sh"


def test_a_64_char_name_and_a_128_char_prefix_parse(pl):
    g = _good()
    name = "a" * 64
    got = pl.parse_list(_with([g[0], "fingerprint " + "p" * 128] + g[2:4] + ["file %s %s" % (_sha(FILES[0][1]), name), g[5],
                                                                              "run " + name]))
    assert got["fingerprint"] == "p" * 128 and got["run"] == name


def test_the_bounds(pl, tmp_path):
    names = ["f%02d" % i for i in range(17)]
    lines = ["sdv-pi5-payload/1", "fingerprint " + PREFIX] + ["file %s %s" % (_sha(b""), n) for n in names] + ["run f00"]
    with pytest.raises(pl.PayloadRefused, match="16"):
        pl.parse_list(_with(lines))
    pl.parse_list(_with(lines[:-2] + ["run f00"]))
    many = ["vhal 0x%08x" % (0x11000000 + i) for i in range(4200)]
    big = _with(["sdv-pi5-payload/1", "fingerprint " + PREFIX] + many + ["file %s a" % _sha(b""), "run a"])
    assert len(big) > 64 * 1024
    with pytest.raises(pl.PayloadRefused, match="65536"):
        pl.parse_list(big)
    d = _payload_dir(tmp_path / "p", [("a", b"\0" * (1024 * 1024 + 1))], "a")
    with pytest.raises(pl.PayloadRefused, match="1048576"):
        pl.check(d)


def test_check_refuses_a_hash_mismatch_an_unlisted_file_a_missing_file_and_a_link(pl, tmp_path):
    d = _payload_dir(tmp_path / "p1", FILES, "a.sh")
    assert pl.check(d)[0] == "sha256:" + _sha((d / "payload.lst").read_bytes())
    (d / "b.conf").write_bytes(b"x 2\n")
    with pytest.raises(pl.PayloadRefused, match="sha256"):
        pl.check(d)
    d = _payload_dir(tmp_path / "p2", FILES, "a.sh")
    (d / "extra").write_bytes(b"")
    with pytest.raises(pl.PayloadRefused, match="not listed"):
        pl.check(d)
    d = _payload_dir(tmp_path / "p3", FILES, "a.sh")
    (d / "b.conf").unlink()
    with pytest.raises(pl.PayloadRefused):
        pl.check(d)
    if os.name == "posix":
        d = _payload_dir(tmp_path / "p4", FILES, "a.sh")
        (d / "b.conf").unlink()
        (tmp_path / "real.conf").write_bytes(FILES[1][1])
        os.symlink(str(tmp_path / "real.conf"), str(d / "b.conf"))
        with pytest.raises(pl.PayloadRefused, match="regular file"):
            pl.check(d)


def test_check_prints_the_digest_and_exits_1_on_a_refusal(pl, tmp_path, capsys):
    d = _payload_dir(tmp_path / "p", FILES, "a.sh")
    assert pl.main(["check", str(d)]) == 0
    assert capsys.readouterr().out == "sha256:%s\n" % _sha((d / "payload.lst").read_bytes())
    (d / "a.sh").write_bytes(b"other\n")
    assert pl.main(["check", str(d)]) == 1
    cap = capsys.readouterr()
    assert cap.out == "" and "refused" in cap.err
    assert pl.main(["nonsense"]) == 2


# --- the push: stand-ins ------------------------------------------------------------------------------------------------

class Clock:
    def __init__(self) -> None:
        self.t = 1000.0
        self.sleeps: List[float] = []

    def __call__(self) -> float:
        return self.t

    def sleep(self, s: float) -> None:
        self.sleeps.append(s)
        self.t += s


class Speed:
    """The databroker's speed leaf, as ota-lite's gate reads it (a simulated vehicle value)."""

    def __init__(self) -> None:
        self.speed: Any = 0

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        if isinstance(self.speed, Exception):
            raise self.speed
        return {p: self.speed for p in paths}


class Device:
    """A fake Pi 5 behind a fake adb: slots, the links, pending and trial, properties, car_service's rows."""

    def __init__(self, clock: Clock) -> None:
        self.clock = clock
        self.reachable = True
        self.root = True
        self.files: Dict[str, Dict[str, bytes]] = {"a": {}, "b": {}}
        self.links: Dict[str, Optional[str]] = {"current": None, "previous": None}
        self.pending: Optional[str] = None
        self.trial = False
        self.accepted: Dict[str, Tuple[int, str]] = {}      # the file `accepted`: kind -> sequence, sha256 of the statement
        self.now = ""                                       # the time the last activate was given
        self.marker = "1"
        self.marker_after_restart: Optional[str] = "1"      # what the launcher's payload sets after a restart
        self.marker_delay = 0.0                             # seconds after the restart before it is set
        self.restarted_at: Optional[float] = None
        self.rows = {ROW1, ROW2}                            # rows car_service answers
        self.rows_after_restart: Optional[set] = None
        self.verify_rc = 0
        self.verify_err = ""
        self.verify_out: Optional[str] = None
        self.fail: Dict[str, int] = {}                      # a command's text -> its exit status
        self.hooks: Dict[str, Any] = {}                     # a command's text -> a callable run before it is answered
        self.state = "device"                               # what `adb get-state` prints
        self.connect_says: Optional[str] = None             # what `adb connect` prints with exit 0 (real adb does, on a refusal)
        self.connect_rc = 0                                 # and the exit status it prints it with
        self.slot_rc = 0                                    # the exit status of the ran slot's getprop, its answer printed
        self.restarts = 0
        self.value_word = "Value: "                         # what stands before the value in a get's answer
        self.writes_trial = True                            # the launcher writes `trial` when it starts a pending slot
        self.ran = "vendor"                                 # vendor.sdv.ota_slot: the slot the launcher exec'd (its start
                                                            # since the boot ran the vendor copy: no current link)
        self.ran_after_restart: Optional[str] = None        # another slot named than the one current names
        self.pending_answer: Optional[str] = None           # what the pending query prints instead of its own answer
        self.exit_over: Dict[str, int] = {}                 # an adb call (get-state, or a shell command's text) -> the exit status
                                                            # it ends with after printing its good answer
        self.execs = True                                   # the launcher reaches its exec (and names the slot)
        self.defer_next_start = False                       # the next restart's start runs late (below)
        self.deferred = False
        self.synced: Dict[str, Dict[str, bytes]] = {"a": {}, "b": {}}   # what a power cut leaves: the files as last synced
        self.start_lag = 0                                  # reads of the ran slot answered before a late start runs

    def rows_now(self) -> set:
        if self.restarted_at is not None and self.rows_after_restart is not None:
            return self.rows_after_restart
        return self.rows

    def marker_now(self) -> str:
        if self.restarted_at is not None and self.marker_after_restart is not None:
            if self.clock() >= self.restarted_at + self.marker_delay:
                return self.marker_after_restart
        return self.marker

    def claim(self, slot: str) -> Tuple[str, Tuple[int, str], str]:
        data = self.files[slot]["statement.json"]
        st = json.loads(data)
        return ("test" if st.get("test") else "release"), (st["sequence"], _sha(data)), st["not_after"]

    def start(self) -> None:
        """The launcher's start, as sdv-ota-launch.sh: a trial never confirmed is rolled back, a pending slot alone gets
        its trial; then it names the slot it execs."""
        if self.pending is not None and self.trial:
            self.shell(VERIFIER + " rollback")
        elif self.pending is not None and self.writes_trial:
            self.trial = True
        self.restarted_at = self.clock()
        if self.execs:
            self.ran = self.ran_after_restart or self.links["current"] or "vendor"

    def shell(self, cmd: str) -> Tuple[int, str, str]:
        if cmd in self.hooks:
            self.hooks[cmd]()
        if self.deferred and cmd == "setprop vendor.sdv.units_restored 0":   # the late start comes before the reset
            self.deferred = False
            self.start()
        if cmd == SLOT_Q:
            if self.deferred and self.start_lag > 0:
                self.start_lag -= 1
            elif self.deferred:
                self.deferred = False
                self.start()
            return self.slot_rc, self.ran + "\n", ""
        if cmd == SLOT_RESET and cmd not in self.fail:
            self.ran = "none"
            return 0, "", ""
        if cmd in self.fail:
            return self.fail[cmd], "", "error: device '%s' offline" % SERIAL
        if cmd == "sync":
            self.synced = {s: dict(f) for s, f in self.files.items()}
            return 0, "", ""
        if cmd == "id -u":
            return 0, ("0\n" if self.root else "2000\n"), ""
        if cmd == PENDING_Q:
            if self.pending_answer is not None:
                return 0, self.pending_answer, ""
            return 0, ("pending\n" if self.pending else "none\n"), ""
        if cmd == CURRENT_Q:
            return 0, (self.links["current"] or "none") + "\n", ""
        if cmd == PREVIOUS_Q:
            return 0, (self.links["previous"] or "none") + "\n", ""
        if cmd == PREVIOUS_DROP:
            self.links["previous"] = None
            return 0, "", ""
        if cmd == TRIAL_Q:                                       # no trial: the && chain prints nothing and fails
            if not self.trial:
                return 1, "", ""
            return 0, "%s\n%s\n" % (self.marker_now(), self.ran), ""
        for s in ("a", "b"):
            if cmd == "rm -rf /data/vendor/sdv-ota/%s && mkdir -p /data/vendor/sdv-ota/%s" % (s, s):
                self.files[s] = {}
                return 0, "", ""
            if cmd == "%s verify %s %s" % (VERIFIER, s, FPX):
                if self.verify_rc:
                    return self.verify_rc, "", self.verify_err
                if self.verify_out is not None:
                    return 0, self.verify_out, ""
                lst = self.files[s].get("payload.lst", b"").decode("ascii")
                return 0, "".join(ln[5:] + "\n" for ln in lst.splitlines() if ln.startswith("vhal ")), ""
            if cmd == "%s activate %s %s" % (VERIFIER, s, FPX):    # as sdv_ota_verify.c's activate
                if self.pending is not None:
                    return 1, "", "sdv-ota-verify: a trial is pending: it is confirmed or rolled back first\n"
                kind, claim, not_after = self.claim(s)
                have = self.accepted.get(kind, (0, ""))
                if claim[0] < have[0] or (claim[0] == have[0] and claim[1] != have[1]) or not_after <= self.now:
                    return 1, "", "sdv-ota-verify: the statement's order or expiry\n"
                if self.links["current"] is not None:
                    self.links["previous"] = self.links["current"]
                elif self.links["previous"] == s:
                    self.links["previous"] = None
                self.trial = False
                self.pending = s
                self.links["current"] = s
                return 0, "", ""
        if cmd.startswith("cmd car_service get-property-value "):
            row = cmd.split()[-1]
            if row in self.rows_now():
                return 0, "HalPropValue{Property ID: X(%s), Area ID: 0x0(0x0), Status: AVAILABLE, %s1}\n" % (row, self.value_word), ""
            return 0, "Status: NOT_AVAILABLE\n", ""
        if cmd == "setprop vendor.sdv.units_restored 0":
            self.marker = "0"
            return 0, "", ""
        if cmd == "setprop ctl.restart vendor.sdv_ota_launch":
            self.restarts += 1
            if self.defer_next_start:
                self.defer_next_start, self.deferred = False, True
            else:
                self.start()
            return 0, "", ""
        if cmd == "getprop vendor.sdv.units_restored":
            return 0, self.marker_now() + "\n", ""
        if cmd == ACCEPTED_Q:
            return 0, "".join("%s %d %s\n" % ((k,) + v) for k, v in sorted(self.accepted.items())), ""
        if cmd == VERIFIER + " confirm":
            if self.pending is not None:
                kind, claim, _ = self.claim(self.pending)
                self.accepted[kind] = claim
            self.pending, self.trial = None, False
            return 0, "", ""
        if cmd == VERIFIER + " rollback":                       # as sdv_ota_verify.c's rollback
            if self.pending is not None and self.links["current"] == self.pending:
                prev = self.links["previous"]
                self.links["current"] = prev if prev != self.pending else None
            self.pending, self.trial = None, False
            self.restarted_at = None
            return 0, "", ""
        return 127, "", "sh: unknown command in the fake: " + cmd

    def write(self, cmd: str, data: Optional[bytes]) -> Tuple[int, str, str]:
        """`adb shell -T 'cat > PATH'` with the file's bytes on stdin."""
        if cmd in self.hooks:
            self.hooks[cmd]()
        if cmd in self.fail:
            return self.fail[cmd], "", "error: closed"
        prefix = "cat > /data/vendor/sdv-ota/"
        assert cmd.startswith(prefix) and isinstance(data, bytes), (cmd, type(data))
        slot, name = cmd[len(prefix):].split("/")
        assert slot in ("a", "b") and "/" not in name
        self.files[slot][name] = data
        return 0, "", ""


class Fake:
    """The runner the push is given: a fake adb (every call logged), a fake docker (the tap's `docker ps`, the bridge's adb
    server container and its inspect) and a stub `ip -j route get`."""

    def __init__(self, clock: Clock, docker: str = DOCKER, ip: str = IP) -> None:
        self.dev = Device(clock)
        self.docker, self.ip = docker, ip
        self.calls: List[List[str]] = []
        self.inputs: List[Optional[bytes]] = []
        self.tap_ids = ""
        self.docker_rc = 0
        self.server: Optional[str] = "running"              # sdv-aaos-adb's state; None: no such container
        self.server_ps_rc = 0                               # the server's `docker ps`: its exit status
        self.server_image = ADB_IMAGE_ID                    # what `docker container inspect` names as its image
        self.route: Any = ROUTE                             # what `ip -j route get` prints (JSON), or an exit status
        self.on_first_adb: Optional[Any] = None             # run at the first adb call
        self.no_connect_after_root = False                  # every `adb connect` after `adb root` fails (the device re-enumerates)
        self.rooted = False

    def __call__(self, argv: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
        argv = list(argv)
        if argv[0] == ADB and VERIFIER + " activate " in argv[-1]:
            m = ACTIVATE.fullmatch(argv[-1])
            assert m is not None, argv[-1]
            argv[-1], self.dev.now = m[1], m[2]
        rc, out, err = self._answer(argv, timeout, data)
        rest = list(argv)[3:]
        key = rest[1] if rest[:1] == ["shell"] and len(rest) == 2 else " ".join(rest)
        if list(argv)[:1] == [ADB] and key in self.dev.exit_over:
            return self.dev.exit_over[key], out, err
        return rc, out, err

    def _answer(self, argv: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
        argv = list(argv)
        self.calls.append(argv)
        self.inputs.append(data)
        assert timeout > 0
        if argv[0] == self.docker:
            assert data is None
            if argv[1:] == SERVER_PS:
                if self.server_ps_rc:
                    return self.server_ps_rc, "", "error during connect: Get http://192.0.2.77:2375/v1.47/containers/json"
                return 0, ("%s sdv-aaos-adb %s\n" % (SERVER_ID, self.server) if self.server else ""), ""
            if argv[1:] == ["container", "inspect", "-f", "{{.Image}}", SERVER_ID]:
                return 0, self.server_image + "\n", ""
            assert argv[1:] == ["ps", "-q", "--no-trunc", "--filter", "label=sdv.aaos.tap"], argv
            return self.docker_rc, self.tap_ids, ("Cannot connect to the Docker daemon" if self.docker_rc else "")
        if argv[0] == self.ip:
            assert argv[1:] == ["-j", "route", "get", HOST] and data is None, argv
            if isinstance(self.route, int):
                return self.route, "", "RTNETLINK answers: Network is unreachable"
            return 0, json.dumps(self.route), ""
        assert argv[0] == ADB, argv
        if self.on_first_adb is not None:
            hook, self.on_first_adb = self.on_first_adb, None
            hook()
        if argv[1:] == ["connect", SERIAL]:
            if self.dev.connect_says is not None:
                return self.dev.connect_rc, self.dev.connect_says, ""
            if not self.dev.reachable or (self.no_connect_after_root and self.rooted):
                return 1, "failed to connect to '%s': Connection refused\n" % SERIAL, ""
            return 0, "connected to %s\n" % SERIAL, ""
        assert argv[1:3] == ["-s", SERIAL], argv
        rest = argv[3:]
        if not self.dev.reachable:
            return 1, "", "error: device '%s' not found" % SERIAL
        if rest == ["get-state"]:
            return 0, self.dev.state + "\n", ""
        if rest in (["root"], ["wait-for-device"]):
            self.rooted = self.rooted or rest == ["root"]
            return 0, "", ""
        if rest[:2] == ["shell", "-T"] and len(rest) == 3:
            return self.dev.write(rest[2], data)
        if rest[:1] == ["push"] and len(rest) == 3:                 # a host path: never sent (see the test of it)
            remote = rest[2]
            slot, name = remote.split("/")[-2:]
            assert remote == "/data/vendor/sdv-ota/%s/%s" % (slot, name)
            self.dev.files[slot][name] = Path(rest[1]).read_bytes()
            return 0, "1 file pushed\n", ""
        if rest[:1] == ["shell"] and len(rest) == 2:
            return self.dev.shell(rest[1])
        return 127, "", "unknown adb call in the fake"

    def shells(self) -> List[str]:
        return [c[4] for c in self.calls if c[0] == ADB and c[3:4] == ["shell"]]

    def adb_rest(self) -> List[List[str]]:
        return [c[3:] if c[1] == "-s" else c[1:] for c in self.calls if c[0] == ADB]

    def writes(self) -> List[str]:
        """The device paths written, by `shell -T 'cat > PATH'` (or by an `adb push`, which the push never makes)."""
        return [r[2][len("cat > "):] if r[0] == "shell" else r[2] for r in self.adb_rest()
                if r[:2] == ["shell", "-T"] or r[:1] == ["push"]]


class Push:
    """The stand-in Orin: keys, a manifest pinning the test key, a statement and its payload, the markers, /proc."""

    def __init__(self, pi5: Any, rel: Any, pl: Any, tmp: Path, keys: Optional[Path] = None) -> None:
        self.pi5, self.rel, self.pl, self.tmp = pi5, rel, pl, tmp
        self.keys = tmp / "keys"
        if keys is not None:                                    # the lockstep's second world: the first one's keys
            shutil.copytree(str(keys), str(self.keys))
        pairs = [(self.keys / (n + ".pem"), self.keys / (n + ".pub.pem")) if keys is not None else _keypair(self.keys, n)
                 for n in ("test", "release", "other")]
        (self.test_key, self.test_pub), (self.rel_key, self.rel_pub), (self.other_key, _) = pairs
        self.state = tmp / "state"
        self.state.mkdir()
        self.armed = tmp / "ota-armed"
        self.armed.write_bytes(b"")
        self.measurement = tmp / "measurement"                  # absent: no measurement session
        self.proc = tmp / "proc"
        (self.proc / "1").mkdir(parents=True)
        (self.proc / "1" / "cmdline").write_bytes(b"/sbin/init\0")
        (self.proc / "self").mkdir()
        self.sys_net = tmp / "sys-net"                         # /sys/class/net: one wired interface
        (self.sys_net / "eth0").mkdir(parents=True)
        self.time_state = tmp / "time-state"
        self.time_state.write_bytes(b"network\n")
        self.clock = Clock()
        self.fake = Fake(self.clock)
        self.source = Speed()
        self.payload = _payload_dir(tmp / "payload", [("car_units_persist.sh", FIRST_SCRIPT.read_bytes())],
                                    "car_units_persist.sh", vhal=(ROW1, ROW2) if ROW1 < ROW2 else (ROW2, ROW1))
        self.digest = "sha256:" + _sha((self.payload / "payload.lst").read_bytes())
        self.manifest = tmp / "manifest.json"
        self.write_manifest()
        self.sdir = tmp / "statements"
        self.sdir.mkdir()
        self.statement_file = self.put(self.statement())

    def write_manifest(self, test_key: bool = True, release_key: bool = True) -> None:
        ota: Dict[str, Any] = {"statements": {"via": "dir", "path": str(self.tmp / "statements")},
                               "release_key": {"pub": str(self.rel_pub), "pin": self.rel.key_pin(self.rel_pub)}}
        if not release_key:
            del ota["release_key"]
        if test_key:
            ota["test_key"] = {"pub": str(self.test_pub), "pin": self.rel.key_pin(self.test_pub)}
        m = {"manifest_version": 1, "host_role": "orin", "arch": "arm64", "written": "2099-01-02", "components": [],
             "scenarios": [], "bench": True, "ota": ota}
        self.manifest.write_text(json.dumps(m), encoding="utf-8")

    def statement(self, test: bool = True, **over: Any) -> Dict[str, Any]:
        st: Dict[str, Any] = {
            "statement": "sdv-ota-release/1", "app": "hard-brake-hazard", "version": "1.3.0",
            "image_id": "sha256:" + "4" * 64, "manifest_digest": "sha256:" + "5" * 64, "arch": "arm64", "host_role": "orin",
            "compat": {"l4t": "R39.2.1", "vss_generation_digest": "sha256:" + "6" * 64, "ota_lite_min": "1.1.0"},
            "allowed_scenarios": ["s42"], "sequence": 1, "companions": [self.digest], "not_after": "2099-12-31T00:00:00Z"}
        if test:
            st["test"] = True
        else:
            st["cloud_gate"] = {"record": "20991231-ota-s1", "run_id": "run-1"}
            st["compat"]["ota_lite_min"] = "1.3.0"
            st["companion_gates"] = [{"companion": self.digest, "record": "20991231-payload", "run_id": "run-1"}]
        st.update(over)
        return st

    def put(self, st: Dict[str, Any], key: Optional[Path] = None, name: str = "4" * 64) -> Path:
        data = self.rel.canonical(st)
        sig = self.rel.sign_bytes(data, key or (self.test_key if st.get("test") else self.rel_key), workdir=str(self.tmp))
        (self.sdir / (name + ".json")).write_bytes(data)
        (self.sdir / (name + ".sig")).write_bytes(sig)
        return self.sdir / (name + ".json")

    def argv(self, **over: str) -> List[str]:
        a = {"--statement": str(self.statement_file), "--payload": str(self.payload), "--serial": SERIAL, "--adb": ADB,
             "--state": str(self.state), "--manifest": str(self.manifest), "--armed-marker": str(self.armed),
             "--measurement-marker": str(self.measurement), "--docker": DOCKER, "--proc": str(self.proc), "--ip": IP,
             "--sys-net": str(self.sys_net), "--time-state": str(self.time_state)}
        a.update(over)
        out = ["push"]
        for k, v in a.items():
            out += [k, v]
        return out

    def run(self, *extra: str, **over: str) -> int:
        return self.pi5.main(self.argv(**over) + list(extra), run=self.fake, source_factory=lambda: self.source,
                             clock=self.clock, sleep=self.clock.sleep)

    def status(self) -> Dict[str, Any]:
        return json.loads((self.state / "pi5-status.json").read_text(encoding="ascii"))

    def log(self) -> List[Dict[str, Any]]:
        return [json.loads(ln) for ln in (self.state / "ota-pi5.jsonl").read_text(encoding="utf-8").splitlines()]

    def refusal(self) -> Tuple[str, str]:
        r = [(e["step"], e["reason"]) for e in self.log() if e["event"] in ("refused", "unreachable")]
        assert len(r) == 1, r
        return r[0]


def pin_adb_image(monkeypatch: Any, pi5: Any) -> None:
    """adb_image.json's image.id stays unset until the adb image is built: the stand-in server's image is the pinned one here."""
    ai = pi5.vhal_orin().ai
    monkeypatch.setattr(ai, "image_pin", lambda *a, **kw: {"tag": "sdv-local/aaos-adb:0.1.0-arm64", "id": ADB_IMAGE_ID,
                                                       "config_digest": "sha256:" + "9" * 64})


@pytest.fixture
def ph(pi5, rel, pl, tmp_path, monkeypatch) -> Push:
    pin_adb_image(monkeypatch, pi5)
    if MISSING:
        pytest.skip("openssl Ed25519: " + MISSING)
    if os.name != "posix":
        pytest.skip("the manifest's path pattern takes POSIX paths only")
    return Push(pi5, rel, pl, tmp_path)


GOOD = [
    ["connect", SERIAL], ["get-state"], ["root"], ["connect", SERIAL], ["wait-for-device"], ["shell", "id -u"],
    ["shell", ACCEPTED_Q], ["shell", SLOT_Q], ["shell", PENDING_Q], ["shell", CURRENT_Q], ["shell", PREVIOUS_Q],
    ["shell", "rm -rf /data/vendor/sdv-ota/a && mkdir -p /data/vendor/sdv-ota/a"],
]
WRITTEN = ("statement.json", "statement.sig", "payload.lst", "car_units_persist.sh")


# --- the push: the order and the good case ----------------------------------------------------------------------------

@pytest.mark.parametrize("word", ["", "own\n", "own-step\n", "orin\n", "none\n", "network2\n", "a-directory", "absent"])
def test_a_push_by_hand_judges_no_statement_on_a_clock_the_time_gate_did_not_set(ph, word):
    ph.time_state.unlink()
    why = "is not network"
    if word == "a-directory":
        ph.time_state.mkdir()
        why = "cannot be read (Is a directory)"
    elif word == "absent":
        why = "cannot be read (No such file or directory)"
    else:
        ph.time_state.write_bytes(word.encode())
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the clock is not checked: the time state " + why)
    assert ph.fake.calls == [] and ph.status()["result"] == "refused"


def test_the_time_states_word_is_read_without_its_blanks(ph):
    ph.time_state.write_bytes(b" \tnetwork\r\n\n")
    assert ph.run() == 0


def test_a_good_push_is_applied_in_order(ph):
    assert ph.run() == 0
    rest = ph.fake.adb_rest()
    assert rest[:len(GOOD)] == GOOD
    pushes = rest[len(GOOD):len(GOOD) + 4]
    assert pushes == [["shell", "-T", "cat > /data/vendor/sdv-ota/a/" + n] for n in WRITTEN]
    rows = sorted([ROW1, ROW2])
    assert rest[len(GOOD) + 4:] == [
        ["shell", "sync"],
        ["shell", "%s verify a %s" % (VERIFIER, FPX)],
        ["shell", "cmd car_service get-property-value " + rows[0]],
        ["shell", "cmd car_service get-property-value " + rows[1]],
        ["shell", "%s activate a %s" % (VERIFIER, FPX)],
        ["shell", "setprop vendor.sdv.units_restored 0"],
        ["shell", "setprop ctl.restart vendor.sdv_ota_launch"],
        ["shell", TRIAL_Q],
        ["shell", "cmd car_service get-property-value " + rows[0]],
        ["shell", VERIFIER + " confirm"],
    ]
    assert ph.fake.calls[:3] == [[DOCKER, "ps", "-q", "--no-trunc", "--filter", "label=sdv.aaos.tap"], [DOCKER] + SERVER_PS,
                                 [DOCKER, "container", "inspect", "-f", "{{.Image}}", SERVER_ID]]
    assert ph.fake.calls[3] == [IP, "-j", "route", "get", HOST] and ph.fake.calls[4] == [ADB, "connect", SERIAL]
    assert ph.fake.dev.files["a"] == {
        "statement.json": ph.statement_file.read_bytes(), "statement.sig": ph.statement_file.with_suffix(".sig").read_bytes(),
        "payload.lst": (ph.payload / "payload.lst").read_bytes(), "car_units_persist.sh": FIRST_SCRIPT.read_bytes()}
    assert ph.fake.dev.links == {"current": "a", "previous": None} and ph.fake.dev.pending is None
    assert ph.status() == {"image_id": "sha256:" + "4" * 64, "payload": ph.digest, "result": "applied"}
    assert (ph.state / "pi5-status.json").read_bytes() == json.dumps(
        {"image_id": "sha256:" + "4" * 64, "payload": ph.digest, "result": "applied"}, separators=(",", ":")).encode("ascii")
    assert not (ph.state / "status.json").exists()


@pytest.mark.parametrize("current,want", [("a", "b"), ("b", "a"), (None, "a")])
def test_the_push_goes_into_the_slot_current_does_not_name(ph, current, want):
    ph.fake.dev.links["current"] = current
    other = {"a": "b", "b": "a"}[want]
    ph.fake.dev.files[other] = {"keep": b"the running slot"}
    assert ph.run() == 0
    assert ["shell", "rm -rf /data/vendor/sdv-ota/%s && mkdir -p /data/vendor/sdv-ota/%s" % (want, want)] in ph.fake.adb_rest()
    assert {w.split("/")[-2] for w in ph.fake.writes()} == {want}
    assert ph.fake.dev.files[other] == {"keep": b"the running slot"}
    assert ph.fake.dev.links == {"current": want, "previous": current}


def test_a_current_link_naming_no_slot_is_refused_before_any_push(ph):
    ph.fake.dev.links["current"] = "../x"
    assert ph.run() == 1
    assert ph.refusal()[0] == "slot"
    assert not ph.fake.writes() and not [r for r in ph.fake.adb_rest() if "rm -rf" in " ".join(r)]
    assert ph.status()["result"] == "refused"


# --- the order: this Orin's record and the Pi 5's ------------------------------------------------------------------------

def _claim(ph: Push) -> Tuple[int, str]:
    data = ph.statement_file.read_bytes()
    return json.loads(data)["sequence"], _sha(data)


def _offer(ph: Push, sequence: int, **over: Any) -> Tuple[int, str]:
    ph.statement_file = ph.put(ph.statement(sequence=sequence, **over))
    return _claim(ph)


def _record(ph: Push, **claims: Tuple[int, str]) -> None:
    (ph.state / "pi5-accepted").write_bytes(b"".join(b"%s %d %s\n" % (n.encode(), q, h.encode()) for n, (q, h) in claims.items()))


def _recorded(ph: Push) -> str:
    return (ph.state / "pi5-accepted").read_text(encoding="ascii")


OTHER = "d" * 64


def test_a_first_push_has_no_record_to_hold_to_and_leaves_one_on_both_sides(ph):
    q, h = _offer(ph, 4)
    seen = []
    ph.fake.dev.hooks[VERIFIER + " confirm"] = lambda: seen.append(_recorded(ph))
    assert ph.run() == 0
    assert seen == ["trying 4 %s\n" % h]                       # what a lost answer would leave
    assert _recorded(ph) == "accepted 4 %s\n" % h and ph.fake.dev.accepted == {"test": (q, h)}
    assert stat.S_IMODE((ph.state / "pi5-accepted").stat().st_mode) == 0o600
    assert [(e["orin"], e["device"], e["lost"]) for e in ph.log() if e["event"] == "accepted"] == [(None, None, False)]


def test_a_newer_statement_raises_both_records_and_the_same_one_goes_in_again(ph):
    _offer(ph, 4)
    assert ph.run() == 0
    q, h = _offer(ph, 7)
    assert ph.run() == 0 and ph.run() == 0
    assert _recorded(ph) == "accepted 7 %s\n" % h and ph.fake.dev.accepted == {"test": (q, h)}


@pytest.mark.parametrize("sequence,reason", [
    (6, "the statement's sequence 6 is below 7, the highest accepted one in this Orin's record"),
    (7, "the statement's sequence 7 was accepted for another statement, by this Orin's record")])
def test_an_older_or_a_second_statement_is_refused_by_the_orins_record_before_any_adb_call(ph, sequence, reason):
    _record(ph, accepted=(7, OTHER))
    _offer(ph, sequence)
    assert ph.run("--after-reset") == 1                        # which never lets an older one in
    assert ph.refusal() == ("anti-rollback", reason)
    assert ph.fake.adb_rest() == [] and ph.status()["result"] == "refused"
    assert _recorded(ph) == "accepted 7 %s\n" % OTHER


@pytest.mark.parametrize("sequence,reason", [
    (6, "the statement's sequence 6 is below 7, the highest accepted one in the Pi 5's record"),
    (7, "the statement's sequence 7 was accepted for another statement, by the Pi 5's record")])
def test_an_older_statement_is_refused_by_the_pi_5s_record_when_the_orin_has_none(ph, sequence, reason):
    """the Orin's state was lost: the board's record still holds, and no slot is touched."""
    ph.fake.dev.accepted = {"test": (7, OTHER)}
    _offer(ph, sequence)
    assert ph.run() == 1
    assert ph.refusal() == ("anti-rollback", reason)
    assert ph.fake.writes() == [] and not [s for s in ph.fake.shells() if "rm -rf" in s or " activate " in s]
    assert not (ph.state / "pi5-accepted").exists()


def test_a_release_record_on_the_pi_5_does_not_hold_a_test_statement(ph):
    ph.fake.dev.accepted = {"release": (90, OTHER)}
    q, h = _offer(ph, 2)
    assert ph.run() == 0
    assert ph.fake.dev.accepted == {"release": (90, OTHER), "test": (q, h)}


@pytest.mark.parametrize("theirs", [None, (6, OTHER), (7, "e" * 64)], ids=["gone", "lowered", "another"])
def test_a_pi_5_record_gone_or_changed_is_refused_until_a_push_by_hand_says_after_reset(ph, theirs):
    """a factory reset, a new card, or the file removed over adb: the Orin sees it at the next push and says so."""
    _record(ph, accepted=(7, OTHER))
    ph.fake.dev.accepted = {} if theirs is None else {"test": theirs}
    q, h = _offer(ph, 8)
    assert ph.run() == 1
    step, reason = ph.refusal()
    assert step == "anti-rollback" and "missing or not this Orin's" in reason and "--after-reset" in reason
    assert ph.fake.writes() == [] and ph.status()["result"] == "refused"
    assert [e["lost"] for e in ph.log() if e["event"] == "accepted"] == [True]
    assert ph.run("--after-reset") == 0
    assert ph.fake.dev.accepted == {"test": (q, h)} and _recorded(ph) == "accepted 8 %s\n" % h


def test_a_pi_5_record_above_the_orins_holds_and_is_not_taken_over(ph):
    _record(ph, accepted=(7, OTHER))
    ph.fake.dev.accepted = {"test": (9, OTHER)}
    _offer(ph, 8)
    assert ph.run() == 1 and ph.refusal()[1].endswith("in the Pi 5's record")
    assert _recorded(ph) == "accepted 7 %s\n" % OTHER


def test_a_confirm_whose_answer_was_lost_counts_at_the_next_push(ph):
    """the Pi 5 confirmed and then went out of reach: the Orin has only `trying`, and the Pi 5's record settles it."""
    dev = ph.fake.dev
    q, h = _offer(ph, 5)
    dev.hooks[VERIFIER + " confirm"] = lambda: dev.fail.update({CURRENT_Q: 255})
    dev.exit_over[VERIFIER + " confirm"] = 255
    assert ph.run() == 1 and ph.status()["result"] == "unreachable"
    assert _recorded(ph) == "trying 5 %s\n" % h and dev.accepted == {"test": (q, h)}
    dev.hooks.clear(), dev.exit_over.clear(), dev.fail.clear()
    ph.fake.calls.clear()
    _offer(ph, 4)
    assert ph.run() == 1
    assert _recorded(ph) == "accepted 5 %s\n" % h and ph.fake.writes() == []
    dev.accepted = {}                                           # and from then on a lost record is seen
    _offer(ph, 6)
    assert ph.run() == 1
    assert [e["lost"] for e in ph.log() if e["event"] == "accepted"] == [False, False, True]


def test_a_confirm_that_never_happened_leaves_the_accepted_record_standing(ph):
    _record(ph, accepted=(3, OTHER), trying=(5, OTHER))
    ph.fake.dev.accepted = {"test": (3, OTHER)}
    q, h = _offer(ph, 4)                                        # below `trying`, which the Pi 5 never took
    assert ph.run() == 0
    assert _recorded(ph) == "accepted 4 %s\n" % h and ph.fake.dev.accepted == {"test": (q, h)}


def test_an_orin_record_that_cannot_be_written_after_the_confirm_undoes_nothing(ph):
    def break_record() -> None:
        (ph.state / "pi5-accepted").unlink()
        (ph.state / "pi5-accepted").mkdir()
    ph.fake.dev.hooks[VERIFIER + " confirm"] = break_record
    assert ph.run() == 0
    assert ph.status()["result"] == "applied" and VERIFIER + " rollback" not in ph.fake.shells()
    assert [e["ok"] for e in ph.log() if e["event"] == "accepted" and "ok" in e] == [False]


def test_a_record_and_a_status_a_short_write_cuts_are_written_whole(pi5, tmp_path, monkeypatch):
    """os.write may take a part (a disk nearly full): a cut pi5-accepted renamed into place would refuse every later push."""
    real = os.write
    monkeypatch.setattr(pi5.os, "write", lambda fd, data: real(fd, bytes(data)[:7]))
    rec = {"accepted": (4, "a" * 64), "trying": (5, "b" * 64)}
    pi5.write_record(tmp_path, rec)
    assert pi5.read_record(tmp_path) == rec
    image = "sha256:" + "c" * 64
    pi5.write_status(tmp_path, image, None, "refused")
    assert json.loads((tmp_path / pi5.STATUS_FILE).read_text()) == {"image_id": image, "payload": None, "result": "refused"}


@pytest.mark.parametrize("body", [
    b"", b"\n", b"accepted 1 " + b"d" * 64, b"accepted 0 " + b"d" * 64 + b"\n", b"accepted 01 " + b"d" * 64 + b"\n",
    b"accepted 1 " + b"D" * 64 + b"\n", b"accepted 1 " + b"d" * 63 + b"\n", b"accepted 12345678901234567 " + b"d" * 64 + b"\n",
    b"other 1 " + b"d" * 64 + b"\n", (b"accepted 1 " + b"d" * 64 + b"\n") * 2, (b"accepted 1 " + b"d" * 64 + b"\n") * 4,
    b"trying 1 " + b"d" * 64 + b"\naccepted 1 " + b"d" * 64 + b"\n", b"accepted 1 " + b"d" * 64 + b"\n\n",
    b"accepted 1 " + b"\xe4" * 64 + b"\n"])
def test_an_orin_record_of_another_form_is_refused_never_read_as_none(ph, body):
    (ph.state / "pi5-accepted").write_bytes(body)
    assert ph.run("--after-reset") == 1
    assert ph.refusal() == ("anti-rollback", "pi5-accepted is not in its form") and ph.fake.adb_rest() == []
    assert (ph.state / "pi5-accepted").read_bytes() == body


@pytest.mark.parametrize("what,why", [("link", "pi5-accepted cannot be opened as a regular file (Too many levels of symbolic links)"),
                                      ("directory", "pi5-accepted is not in its form"), ("fifo", "pi5-accepted is not in its form")])
def test_an_orin_record_that_is_no_regular_file_is_refused(ph, what, why):
    f = ph.state / "pi5-accepted"
    if what == "link":
        os.symlink("elsewhere", str(f))
    elif what == "directory":
        f.mkdir()
    else:
        os.mkfifo(str(f))
    assert ph.run() == 1 and ph.refusal() == ("anti-rollback", why)


@pytest.mark.parametrize("answer", ["none\n", "test 0 " + "d" * 64 + "\n", "test 1 " + "d" * 64,
                                    "test 1 %s\nrelease 1 %s\n" % (OTHER, OTHER), "\n"])
def test_a_pi_5_record_answered_in_another_form_is_refused(ph, answer, monkeypatch):
    dev = ph.fake.dev
    shell = dev.shell
    monkeypatch.setattr(dev, "shell", lambda cmd: (0, answer, "") if cmd == ACCEPTED_Q else shell(cmd))
    assert ph.run("--after-reset") == 1
    assert ph.refusal() == ("anti-rollback", "the Pi 5's record of the highest accepted statement is not in its form")
    assert ph.fake.writes() == []


@pytest.mark.parametrize("rc,hint", [
    (2, ": its verifier is probably an older one that keeps no record; install the new vendor image first"), (1, "")])
def test_a_verifier_that_gives_no_record_ends_the_push(ph, rc, hint):
    """an image whose verifier does not know the word answers its usage, exit 2: the refusal says what to do."""
    ph.fake.dev.fail[ACCEPTED_Q] = rc
    assert ph.run("--after-reset") == 1
    assert ph.refusal() == ("anti-rollback", "the Pi 5's record of the highest accepted statement could not be read (exit %d)%s" % (rc, hint))
    assert ph.status()["result"] == "refused" and ph.fake.writes() == []


def test_a_pi_5_lost_at_its_record_is_unreachable(ph):
    dev = ph.fake.dev
    dev.fail[ACCEPTED_Q] = 255
    dev.hooks[ACCEPTED_Q] = lambda: setattr(dev, "reachable", False)
    assert ph.run() == 1
    assert ph.refusal()[0] == "anti-rollback" and ph.status()["result"] == "unreachable"


def test_activate_is_given_the_orins_time(ph):
    before = int(time.time())
    assert ph.run() == 0
    if isinstance(ph.pi5, World):                               # in lockstep: the test's clock
        before = int(_wall(ph.clock)) - 10
    got = datetime.datetime.strptime(ph.fake.dev.now, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    assert before <= got <= before + 60


def test_the_hooks_push_has_no_way_over_a_lost_record(pi5):
    sub = pi5.build_parser()._subparsers._group_actions[0].choices
    assert "--after-reset" in sub["push"].format_help()
    assert "after_reset=False" in inspect.getsource(pi5.push_verified)


# --- the Orin's own checks ----------------------------------------------------------------------------------------------

def test_a_release_signed_by_the_test_key_is_refused_before_any_adb_call(ph):
    f = ph.put(ph.statement(test=False), key=ph.test_key, name="r" * 8)
    assert ph.run(**{"--statement": str(f)}) == 1
    assert ph.refusal() == ("statement", "the signature does not verify under the public key")
    assert ph.fake.calls == []
    assert ph.status() == {"image_id": "sha256:" + "4" * 64, "payload": None, "result": "refused"}


@pytest.mark.parametrize("kind", ["release", "test"])
def test_a_statement_of_a_kind_whose_key_is_not_pinned_is_refused(ph, kind):
    ph.write_manifest(test_key=kind != "test", release_key=kind != "release")
    f = ph.put(ph.statement(test=kind == "test"), name="r" * 8)
    assert ph.run(**{"--statement": str(f)}) == 1
    assert ph.refusal() == ("statement", "a %s statement, and no %s key is pinned" % (kind, kind))
    assert ph.fake.calls == []


def test_a_release_whose_companion_has_no_gate_is_refused(ph):
    st = ph.statement(test=False)
    del st["companion_gates"]
    f = ph.put(st, name="c" * 8)
    assert ph.run(**{"--statement": str(f)}) == 1
    assert ph.refusal()[0] == "statement" and "outside the format" in ph.refusal()[1]
    assert ph.fake.calls == []


def test_a_release_reaches_the_board_under_the_release_key_and_counts_apart_from_the_test_statements(ph):
    """The payload of a release is confirmed, and its sequences are of its own kind on both sides."""
    ph.statement_file = ph.put(ph.statement(sequence=5))
    assert ph.run() == 0
    f = ph.put(ph.statement(test=False, sequence=1), name="r" * 8)
    data = f.read_bytes()
    assert ph.run(**{"--statement": str(f)}) == 0
    assert ph.status()["result"] == "applied"
    assert (ph.state / "pi5-accepted-release").read_text() == "accepted 1 %s\n" % _sha(data)
    assert (ph.state / "pi5-accepted").read_text().startswith("accepted 5 ")
    other = ph.put(ph.statement(test=False, sequence=1, version="1.3.1"), name="s" * 8)
    assert ph.run(**{"--statement": str(other)}) == 1
    assert ph.log()[-2]["step"] == "anti-rollback" and "was accepted for another statement" in ph.log()[-2]["reason"]


@pytest.mark.parametrize("what", ["flipped", "other-key", "release-key", "lapsed", "not-canonical", "short-sig"])
def test_a_statement_that_does_not_verify_under_the_test_pin_is_refused(ph, what):
    st = ph.statement()
    if what == "lapsed":
        st["not_after"] = "2000-01-01T00:00:00Z"
    f = ph.put(st, key={"other-key": ph.other_key, "release-key": ph.rel_key}.get(what))
    sig = f.with_suffix(".sig")
    if what == "flipped":
        b = bytearray(sig.read_bytes())
        b[0] ^= 1
        sig.write_bytes(bytes(b))
    if what == "short-sig":
        sig.write_bytes(sig.read_bytes()[:63])
    if what == "not-canonical":
        data = json.dumps(st, sort_keys=True, indent=1).encode("ascii")
        f.write_bytes(data)
        sig.write_bytes(ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp)))
    assert ph.run() == 1
    assert ph.refusal()[0] == "statement"
    assert ph.fake.calls == []


def test_a_payload_that_is_no_companion_of_the_statement_is_refused(ph):
    f = ph.put(ph.statement(companions=["sha256:" + "7" * 64]))
    assert ph.run(**{"--statement": str(f)}) == 1
    assert ph.refusal() == ("payload", "the payload's digest is none of the statement's companions")
    assert ph.fake.calls == []
    assert ph.status() == {"image_id": "sha256:" + "4" * 64, "payload": ph.digest, "result": "refused"}


def test_a_payload_outside_its_format_is_refused(ph):
    (ph.payload / "extra").write_bytes(b"")
    assert ph.run() == 1
    assert ph.refusal()[0] == "payload"
    assert ph.fake.calls == []


# --- may it run ---------------------------------------------------------------------------------------------------------

def test_no_armed_marker_refuses_before_any_adb_call(ph):
    ph.armed.unlink()
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the ota-armed marker is not set")
    assert ph.fake.calls == []


def test_an_armed_marker_that_is_a_link_to_nothing_is_not_set(ph):
    ph.armed.unlink()
    os.symlink(str(ph.tmp / "nothing-here"), str(ph.armed))
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the ota-armed marker is not set") and ph.fake.calls == []


@pytest.mark.parametrize("speed", [5, 0.5, True, None, RuntimeError("no broker"), -1.5])
def test_a_vehicle_not_parked_refuses_before_any_adb_call(ph, speed):
    ph.source.speed = speed
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the vehicle is not parked")
    assert ph.fake.calls == []


def test_no_speed_source_is_not_parked(ph, pi5):
    def broken() -> Any:
        raise ConnectionError("no databroker")
    rc = pi5.main(ph.argv(), run=ph.fake, source_factory=broken, clock=ph.clock, sleep=ph.clock.sleep)
    assert rc == 1
    assert ph.refusal() == ("may-run", "the vehicle is not parked")
    assert ph.fake.calls == []


def test_a_running_tap_container_refuses(ph):
    ph.fake.tap_ids = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef\n"
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the bridge's sink is not idle: a running container labelled sdv.aaos.tap")
    assert [c[0] for c in ph.fake.calls] == [DOCKER]


@pytest.mark.parametrize("argv", [
    [b"python3", b"/home/user/sdv/aaos/vhal_sink.py", b"--form", b"board"],
    [b"/usr/bin/python3", b"-B", b"vhal_sink.py"],
    [b"vhal_sink.py"],
])
def test_a_vhal_sink_process_refuses(ph, argv):
    (ph.proc / "4242").mkdir()
    (ph.proc / "4242" / "cmdline").write_bytes(b"\0".join(argv) + b"\0")
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "the bridge's sink is not idle: a vhal_sink.py process (pid 4242)")
    assert [c[0] for c in ph.fake.calls] == [DOCKER]


def test_a_process_merely_naming_the_sink_in_another_word_does_not_refuse(ph):
    (ph.proc / "4243").mkdir()
    (ph.proc / "4243" / "cmdline").write_bytes(b"less\0vhal_sink.py.txt\0")
    assert ph.run() == 0


def test_a_docker_ps_that_fails_refuses(ph):
    ph.fake.docker_rc = 1
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "docker ps failed (exit 1): whether the bridge's sink runs cannot be read")
    assert [c[0] for c in ph.fake.calls] == [DOCKER]


# --- the device ---------------------------------------------------------------------------------------------------------

def test_an_unreachable_device_is_unreachable_and_nothing_is_pushed(ph):
    ph.fake.dev.reachable = False
    assert ph.run() == 1
    assert ph.refusal()[0] == "device"
    assert ph.fake.adb_rest() == [["connect", SERIAL]]
    assert ph.status() == {"image_id": "sha256:" + "4" * 64, "payload": ph.digest, "result": "unreachable"}


def test_a_connect_that_exits_0_and_prints_a_failure_is_unreachable_with_nothing_pushed(ph):
    """real adb exits 0 with `failed to connect to ...`: no line says connected, so nothing goes on."""
    ph.fake.dev.connect_says = "failed to connect to '%s': Connection refused\n" % SERIAL
    assert ph.run() == 1
    assert ph.refusal()[0] == "device"
    assert ph.status()["result"] == "unreachable"
    assert ph.fake.adb_rest() == [["connect", SERIAL]]
    assert ph.fake.writes() == []


def test_a_connect_that_prints_connected_and_exits_1_is_unreachable_with_nothing_pushed(ph):
    ph.fake.dev.connect_says, ph.fake.dev.connect_rc = "connected to %s\n" % SERIAL, 1
    assert ph.run() == 1
    assert ph.refusal() == ("device", "adb connect did not answer the serial connected")
    assert ph.status()["result"] == "unreachable"
    assert ph.fake.adb_rest() == [["connect", SERIAL]]


@pytest.mark.parametrize("call,step,reason,result", [
    ("get-state", "device", "adb get-state did not answer device (exit 1)", "unreachable"),
    ("id -u", "device", "adb shell did not answer (exit 1)", "unreachable"),
    (PENDING_Q, "slot", "whether a trial is pending could not be read (exit 1)", "refused"),
    (CURRENT_Q, "slot", "the current link could not be read (exit 1)", "unreachable"),
    ("cmd car_service get-property-value " + ROW1, "vhal", "row %s does not answer a get" % ROW1, "refused"),
], ids=["get-state", "id", "pending", "current", "row"])
def test_an_adb_call_that_prints_its_good_answer_and_exits_1_is_a_failed_call(ph, call, step, reason, result):
    """the exit status is read before the answer; a good answer printed by a call that failed counts for nothing."""
    ph.fake.dev.exit_over[call] = 1
    assert ph.run() == 1
    assert ph.refusal() == (step, reason)
    assert ph.status()["result"] == result
    assert not [s for s in ph.fake.shells() if " activate " in s]


def test_a_confirmation_read_that_prints_its_good_answer_and_exits_1_is_no_confirmation(ph):
    """the trial query is read by its exit status too: the trial is rolled back."""
    ph.fake.dev.exit_over[TRIAL_Q] = 1
    assert ph.run() == 1
    assert VERIFIER + " confirm" not in ph.fake.shells()
    assert ph.status()["result"] == "rolled-back"
    assert ph.clock.t - 1000.0 >= 60.0


def test_a_ran_slot_named_by_a_getprop_that_fails_is_no_exec_seen(ph):
    """The launcher's exec is read from getprop's answer only when getprop answered: exit 1 until the bound ends the push."""
    ph.fake.dev.ran, ph.fake.dev.slot_rc = "a", 1
    assert ph.run() == 1
    assert ph.refusal()[0] == "slot" and "named no slot it ran within 60 s" in ph.refusal()[1]
    assert ph.status()["result"] == "refused"                  # the device still answers get-state
    assert ph.clock.sleeps == [2.0] * 30
    assert ph.fake.shells() == ["id -u", ACCEPTED_Q] + [SLOT_Q] * 31 and ph.fake.writes() == []


def test_a_device_whose_shell_is_not_root_is_refused(ph):
    ph.fake.dev.root = False
    assert ph.run() == 1
    assert ph.refusal() == ("device", "the device's adb shell is not root")
    assert ph.status()["result"] == "refused"
    assert not ph.fake.writes()


def test_a_refusal_of_the_devices_verifier_activates_nothing(ph):
    ph.fake.dev.verify_rc = 1
    ph.fake.dev.verify_err = "sdv-ota-verify: the fingerprint does not start with the payload's prefix\n"
    assert ph.run() == 1
    assert ph.refusal() == ("verify", "the device's verifier refused or did not run (exit 1): sdv-ota-verify: the "
                                      "fingerprint does not start with the payload's prefix")
    assert not [s for s in ph.fake.shells() if " activate " in s or "ctl.restart" in s]
    assert ph.fake.dev.links["current"] is None


def test_rows_the_device_prints_must_be_the_lists(ph):
    ph.fake.dev.verify_out = ROW1 + "\n"
    assert ph.run() == 1
    assert ph.refusal() == ("verify", "the device's verifier printed other rows than the payload lists")
    assert not [s for s in ph.fake.shells() if " activate " in s]


def test_a_pending_trial_whose_rollback_is_not_followed_by_a_restart_ends_the_push_at_slot(ph):
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.fail["setprop ctl.restart vendor.sdv_ota_launch"] = 1
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "the launcher could not be restarted after an earlier trial was rolled back")
    assert ph.status()["result"] == "refused" and not ph.fake.writes()
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}


def test_a_get_that_does_not_give_its_value_is_no_answer(ph):
    ph.fake.dev.value_word = "Value:"
    assert ph.run() == 1
    assert ph.refusal() == ("vhal", "row %s does not answer a get" % ROW2)


@pytest.mark.parametrize("n", [200, 201])
def test_a_verifiers_line_is_shown_up_to_its_bound(ph, n):
    ph.fake.dev.verify_rc = 1
    ph.fake.dev.verify_err = "sdv-ota-verify: " + "a" * n + "\n"
    assert ph.run() == 1
    shown = "sdv-ota-verify: " + "a" * n if n == 200 else "(the device's message is not shown)"
    assert ph.refusal() == ("verify", "the device's verifier refused or did not run (exit 1): " + shown)


def test_a_verifiers_line_with_a_nul_byte_is_not_shown(ph):
    ph.fake.dev.verify_rc = 1
    ph.fake.dev.verify_err = "sdv-ota-verify: a\0b\n"
    assert ph.run() == 1
    assert ph.refusal() == ("verify", "the device's verifier refused or did not run (exit 1): (the device's message is not shown)")


def test_a_row_that_does_not_answer_refuses_before_activate(ph):
    ph.fake.dev.rows = {ROW1}
    assert ph.run() == 1
    assert ph.refusal() == ("vhal", "row %s does not answer a get" % ROW2)
    assert not [s for s in ph.fake.shells() if " activate " in s]


def test_a_failed_push_is_refused_before_verify(ph):
    ph.fake.dev.fail["cat > /data/vendor/sdv-ota/a/payload.lst"] = 1
    assert ph.run() == 1
    assert ph.refusal() == ("push", "the write of payload.lst failed (exit 1)")
    assert ph.status()["result"] == "refused"
    assert not [s for s in ph.fake.shells() if " verify " in s]


def test_the_slots_files_are_synced_before_activate_makes_it_current(ph):
    """A power cut right after the confirm: the links are durable (the verifier syncs them), so the files must be too."""
    dev, seen = ph.fake.dev, []
    dev.hooks["%s activate a %s" % (VERIFIER, FPX)] = lambda: seen.append(dict(dev.synced["a"]))
    assert ph.run() == 0
    assert set(seen[0]) == set(WRITTEN) and seen == [dev.files["a"]]


def test_a_sync_that_fails_is_refused_before_verify_and_nothing_is_activated(ph):
    ph.fake.dev.fail["sync"] = 1
    assert ph.run() == 1
    assert ph.refusal() == ("push", "the slot's files could not be synced (exit 1)")
    assert ph.status()["result"] == "refused" and ph.fake.dev.links["current"] is None
    assert not [s for s in ph.fake.shells() if " verify " in s or " activate " in s]


def test_a_device_that_drops_during_the_push_is_unreachable(ph):
    """a write that fails because the device went away is unreachable, not refused."""
    def drop() -> None:
        ph.fake.dev.reachable = False
    ph.fake.dev.hooks["cat > /data/vendor/sdv-ota/a/statement.sig"] = drop
    ph.fake.dev.fail["cat > /data/vendor/sdv-ota/a/statement.sig"] = 255
    assert ph.run() == 1
    assert ph.refusal() == ("push", "the write of statement.sig failed (exit 255)")
    assert ph.status()["result"] == "unreachable"
    assert ph.fake.adb_rest()[-1] == ["get-state"]


def test_no_adb_argument_names_a_path_of_the_orin_and_the_bytes_go_on_stdin(ph):
    """orin-adb runs adb in a container that sees no path of the Orin's, so a file goes as `shell -T 'cat >
    PATH'` with its bytes on stdin, never as a host path in an adb argument."""
    assert ph.run() == 0
    for argv, data in zip(ph.fake.calls, ph.fake.inputs):
        if argv[0] != ADB:
            continue
        for word in argv:
            assert str(ph.tmp) not in word, argv
        if argv[3:5] == ["shell", "-T"]:
            name = argv[5].rsplit("/", 1)[1]
            assert data == ph.fake.dev.files["a"][name] and data
        else:
            assert data is None, argv
    assert sorted(ph.fake.dev.files["a"]) == sorted(WRITTEN)
    assert not [r for r in ph.fake.adb_rest() if r[0] == "push"]


def test_the_bytes_written_are_the_bytes_the_orin_checked(ph):
    """A payload file changed on the Orin after its check: the device gets the checked bytes (its verify would refuse
    the changed ones), never a second read."""
    first = (ph.payload / "car_units_persist.sh").read_bytes()

    def change() -> None:
        (ph.payload / "car_units_persist.sh").write_bytes(b"echo changed\n")
    ph.fake.dev.hooks["rm -rf /data/vendor/sdv-ota/a && mkdir -p /data/vendor/sdv-ota/a"] = change
    assert ph.run() == 0
    assert ph.fake.dev.files["a"]["car_units_persist.sh"] == first


def test_a_pending_trial_is_rolled_back_before_the_slot_is_chosen(ph):
    """an earlier push ended unreachable after activate (current b unconfirmed, previous a confirmed,
    pending b, trial). The next push rolls the trial back first, so slot a (the last confirmed payload) is never emptied."""
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    assert ph.run() == 0
    sh = ph.fake.shells()
    i_rb = sh.index(VERIFIER + " rollback")
    assert sh.index(PENDING_Q) < i_rb < sh.index("setprop ctl.restart vendor.sdv_ota_launch") \
        < sh.index("readlink /data/vendor/sdv-ota/current || echo none")
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}
    assert set(dev.files["b"]) == set(WRITTEN)
    assert dev.links == {"current": "b", "previous": "a"} and dev.pending is None
    assert ph.status()["result"] == "applied"


def test_a_pending_trial_that_cannot_be_rolled_back_empties_no_slot(ph):
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.fail[VERIFIER + " rollback"] = 1
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "an earlier trial is pending and could not be rolled back (exit 1)")
    assert not ph.fake.writes() and not [r for r in ph.fake.adb_rest() if "rm -rf" in " ".join(r)]
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}


def test_after_a_pending_trials_rollback_the_push_waits_for_the_launchers_exec_before_activate(ph):
    """the launcher restarted after the rollback reaches its pending check late (the fake's late start). The
    push sets vendor.sdv.ota_slot to none before that restart and polls it until the launcher names the slot it exec'd, so
    that start never takes the pending slot activate writes for its own trial (which the push's own restart would then
    roll back): applied."""
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.ran = "b"                                             # the last start exec'd b
    dev.defer_next_start, dev.start_lag = True, 1
    assert ph.run() == 0
    assert ph.status()["result"] == "applied"
    sh = ph.fake.shells()
    i_restart = sh.index("setprop ctl.restart vendor.sdv_ota_launch")
    assert sh.index(SLOT_Q) < sh.index(PENDING_Q) < sh.index(VERIFIER + " rollback") < sh.index(SLOT_RESET) < i_restart \
        < sh.index(SLOT_Q, i_restart) < sh.index(CURRENT_Q)
    assert sh.count(SLOT_Q) == 3
    assert dev.links == {"current": "b", "previous": "a"} and dev.pending is None


def test_a_launcher_that_names_no_slot_after_the_rollback_ends_the_push_at_slot_with_nothing_written(ph):
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.execs = False
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "the launcher named no slot it ran within 60 s of its restart")
    assert ph.status()["result"] == "refused"
    assert not ph.fake.writes() and not [r for r in ph.fake.adb_rest() if "rm -rf" in " ".join(r)]
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}
    assert ph.clock.sleeps and set(ph.clock.sleeps) == {2.0} and ph.clock.t - 1000.0 >= 60.0


def test_after_a_rollback_that_leaves_no_slot_the_launchers_vendor_copy_is_its_exec_and_the_push_goes_on(ph):
    """a first trial left pending with no `previous`: the rollback leaves no current link, so the restarted
    launcher execs the vendor copy and names `vendor`. The push takes that as the launcher's exec at its first read, with
    no wait, and goes on to activate: applied."""
    dev = ph.fake.dev
    dev.links = {"current": "a", "previous": None}
    dev.pending, dev.trial = "a", True
    dev.ran = "a"
    assert ph.run() == 0
    assert ph.status()["result"] == "applied"
    sh = ph.fake.shells()
    i_restart = sh.index("setprop ctl.restart vendor.sdv_ota_launch")
    assert sh.index(VERIFIER + " rollback") < sh.index(SLOT_RESET) < i_restart < sh.index(SLOT_Q, i_restart) \
        < sh.index(CURRENT_Q) < sh.index("%s activate a %s" % (VERIFIER, FPX))
    assert sh.count(SLOT_Q) == 2
    assert dev.links == {"current": "a", "previous": None} and dev.pending is None and dev.ran == "a"


def test_a_ran_slot_reset_that_fails_after_the_rollback_ends_the_push_at_slot_with_no_restart_and_no_activate(ph):
    """the push resets vendor.sdv.ota_slot to none before it restarts the launcher; a reset that fails stops
    the push at `slot` (the device still answers: refused), with no restart, nothing written and no activate."""
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.pending, dev.trial = "b", True
    dev.fail[SLOT_RESET] = 1
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "the ran-slot property could not be reset (exit 1)")
    assert ph.status()["result"] == "refused"
    sh = ph.fake.shells()
    assert "setprop ctl.restart vendor.sdv_ota_launch" not in sh and not [s for s in sh if " activate " in s]
    assert not ph.fake.writes()


# --- a launcher start still to come is waited for on every push ---------------------------------------------------------

def test_a_launcher_start_still_to_come_after_the_boot_is_waited_for_before_the_pending_query(ph):
    """a push begun before the launcher's start since the boot has run (vendor.sdv.ota_slot still unset, the
    fake's late start). With no pending, the push still polls the ran slot before it reads `pending`, so that start is
    past its pending check and never takes the `pending` activate writes for its own trial (which the push's own restart
    would then roll back, the good slot with it): applied, a confirmed."""
    dev = ph.fake.dev
    dev.links = {"current": "a", "previous": None}
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.ran = ""                                              # a property never set since the boot reads empty
    dev.deferred, dev.start_lag = True, 1
    assert ph.run() == 0
    assert ph.status()["result"] == "applied"
    sh = ph.fake.shells()
    assert sh[:4] == ["id -u", ACCEPTED_Q, SLOT_Q, SLOT_Q] and sh[4] == PENDING_Q
    assert ph.clock.sleeps[:1] == [2.0]
    assert dev.links == {"current": "b", "previous": "a"} and dev.pending is None and dev.restarts == 1
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}


def test_a_launcher_that_names_no_slot_since_the_boot_ends_the_push_at_slot_before_the_pending_query(ph):
    """the launcher never reaches its exec (no slot named within the bound): the push ends at `slot` before it
    reads `pending`, with nothing written, nothing activated and no restart."""
    dev = ph.fake.dev
    dev.links = {"current": "a", "previous": None}
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.ran = ""
    dev.execs = False
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "the launcher named no slot it ran within 60 s: its start since the boot or its last "
                                    "restart has not reached its exec")
    assert ph.status()["result"] == "refused"
    sh = ph.fake.shells()
    assert PENDING_Q not in sh and not [s for s in sh if " activate " in s or "ctl.restart" in s or "rm -rf" in s]
    assert not ph.fake.writes() and dev.files["a"] == {"keep": b"the last confirmed payload"}
    assert set(ph.clock.sleeps) == {2.0} and ph.clock.t - 1000.0 >= 60.0


def test_a_rolled_back_pushs_closing_restart_leaves_no_slot_named_so_the_next_push_waits_for_that_start(ph):
    """a push rolled back (no marker) sets vendor.sdv.ota_slot to `none` before its closing restart, so the
    next push, begun while that start is still to come, reads no stale slot name: it waits until the start has named
    its exec, past its pending check, and is applied with the confirmed slot a kept as `previous`."""
    dev = ph.fake.dev
    dev.links = {"current": "a", "previous": None}
    dev.files["a"] = {"keep": b"the last confirmed payload"}
    dev.ran = "a"
    dev.marker_after_restart = "0"

    def late_closing_start() -> None:                          # the restart after this rollback starts late
        dev.defer_next_start, dev.start_lag = True, 1
    dev.hooks[VERIFIER + " rollback"] = late_closing_start
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    sh = ph.fake.shells()
    assert sh[-6:] == [VERIFIER + " rollback"] + STATE_READ + [SLOT_RESET, "setprop ctl.restart vendor.sdv_ota_launch"]
    assert dev.deferred and dev.ran == "none" and dev.links == {"current": "a", "previous": "a"}
    del dev.hooks[VERIFIER + " rollback"]
    dev.marker_after_restart = "1"
    ph.fake.calls.clear()
    assert ph.run() == 0
    assert ph.status()["result"] == "applied"
    sh = ph.fake.shells()
    assert sh[:4] == ["id -u", ACCEPTED_Q, SLOT_Q, SLOT_Q] and sh[4] == PENDING_Q
    assert dev.links == {"current": "b", "previous": "a"} and dev.pending is None
    assert dev.files["a"] == {"keep": b"the last confirmed payload"}


def test_a_ran_slot_reset_that_fails_before_the_closing_restart_is_logged_and_the_launcher_still_restarted(ph):
    """the rollback's reset of vendor.sdv.ota_slot fails: the restart is made all the same (the rolled-back
    slot must stop running) and the failure is logged at `slot`: rolled-back."""
    dev = ph.fake.dev
    dev.marker_after_restart = "0"
    dev.fail[SLOT_RESET] = 1
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert ph.fake.shells()[-6:] == [VERIFIER + " rollback"] + STATE_READ + [SLOT_RESET, "setprop ctl.restart vendor.sdv_ota_launch"]
    assert [(e["ok"], e["reason"]) for e in ph.log() if e["event"] == "slot" and "ok" in e] == [
        (False, "the ran-slot property could not be reset before the restart (exit 1)")]


def test_get_state_answering_other_than_device_is_unreachable_with_nothing_pushed(ph):
    """`adb get-state` exits 0 for an offline or unauthorized device: only `device` goes on."""
    for state in ("offline", "unauthorized"):
        ph.fake.calls.clear()
        ph.fake.dev.state = state
        assert ph.run() == 1
        assert ph.status()["result"] == "unreachable"
        assert ph.fake.adb_rest() == [["connect", SERIAL], ["get-state"]]


def test_a_measurement_marker_refuses_before_any_adb_call(ph):
    """a measurement session marked (ota-lite's marker, which its own switch path reads) refuses."""
    ph.measurement.write_bytes(b"")
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "a measurement session is marked")
    assert ph.fake.calls == []


def test_a_process_table_that_cannot_be_read_refuses_with_a_status(ph):
    """a --proc that does not exist refuses at may-run, writes the status, and asks no adb."""
    assert ph.run(**{"--proc": str(ph.tmp / "no-proc")}) == 1
    assert ph.refusal()[0] == "may-run"
    assert ph.status()["result"] == "refused"
    assert [c[0] for c in ph.fake.calls] == [DOCKER]


def test_a_log_write_failing_after_activate_ends_in_a_rollback(ph):
    """an error on the Orin after activate (here the log can no longer be appended) rolls back and writes the
    status; it never leaves the trial with no rollback and no status."""
    log = ph.state / "ota-pi5.jsonl"

    def break_log() -> None:
        log.unlink()
        log.mkdir()
    ph.fake.dev.hooks["%s activate a %s" % (VERIFIER, FPX)] = break_log
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    sh = ph.fake.shells()
    assert sh.index("%s activate a %s" % (VERIFIER, FPX)) < sh.index(VERIFIER + " rollback")
    assert VERIFIER + " confirm" not in sh
    assert ph.fake.dev.links["current"] is None and ph.fake.dev.pending is None


def test_a_log_write_failing_before_activate_is_refused_with_a_status(ph):
    """a log that cannot be appended (here a directory) is an OSError before activate (no method is patched):
    refused, the status written, no call made."""
    (ph.state / "ota-pi5.jsonl").mkdir()
    assert ph.run() == 1
    assert ph.status() == {"image_id": None, "payload": None, "result": "refused"} and ph.fake.calls == []


def test_a_launcher_not_restarted_after_the_rollback_is_unreachable_at_rollback(ph):
    """The rollback is made and its closing restart fails: the rolled-back slot may still run, so never rolled-back."""
    dev = ph.fake.dev
    restart = "setprop ctl.restart vendor.sdv_ota_launch"
    dev.marker_after_restart = "0"
    dev.hooks[VERIFIER + " rollback"] = lambda: dev.fail.update({restart: 1})
    assert ph.run() == 1
    assert ph.status()["result"] == "unreachable"
    assert ph.refusal() == ("rollback", "the launcher could not be restarted after the rollback: it runs the rolled-back "
                                        "slot at its next start")


def test_a_slot_that_cannot_be_emptied_ends_the_push_with_nothing_written(ph):
    ph.fake.dev.fail["rm -rf /data/vendor/sdv-ota/a && mkdir -p /data/vendor/sdv-ota/a"] = 1
    assert ph.run() == 1
    assert ph.status()["result"] == "refused"
    assert ph.refusal() == ("push", "the slot could not be emptied (exit 1)")
    assert ph.fake.writes() == [] and not [s for s in ph.fake.shells() if "activate" in s]


def test_a_marker_that_cannot_be_reset_is_rolled_back_and_never_confirmed(ph):
    """An old start's 1 would otherwise stand as this trial's confirmation."""
    ph.fake.dev.fail["setprop vendor.sdv.units_restored 0"] = 1
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert VERIFIER + " confirm" not in ph.fake.shells()
    assert ("restart", False, "the marker could not be reset (exit 1)") in [
        (e["event"], e.get("ok"), e.get("reason")) for e in ph.log()]


def test_any_error_after_activate_ends_in_a_rollback_with_its_kind_logged(ph):
    """an error after activate that is no OSError (here one raised in the marker's reset) rolls back and writes
    the status too; the device never keeps the pending trial until the launcher's next start."""
    def boom() -> None:
        raise RuntimeError("an error that is no OSError")
    ph.fake.dev.hooks["setprop vendor.sdv.units_restored 0"] = boom
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    sh = ph.fake.shells()
    assert sh.index("%s activate a %s" % (VERIFIER, FPX)) < sh.index(VERIFIER + " rollback")
    assert ph.fake.dev.pending is None and ph.fake.dev.links["current"] is None
    assert [(e["step"], e["reason"], e["result"]) for e in ph.log() if e["event"] == "error"] == [
        ("confirm", "an error on the Orin (RuntimeError)", "rolled-back")]


def test_an_error_before_activate_that_is_no_oserror_is_raised_and_nothing_is_activated(ph, pi5):
    """Before activate nothing is pending, so an error that is no OSError is not dressed as a
    refusal: it reaches the caller (under ota-lite's hook, pi5-error), with no status written."""
    def boom() -> None:
        raise RuntimeError("an error that is no OSError")
    ph.fake.dev.hooks["id -u"] = boom
    with pytest.raises(RuntimeError):
        ph.run()
    assert not (ph.state / "pi5-status.json").exists()
    assert not [s for s in ph.fake.shells() if "activate" in s]


def test_an_oserror_before_activate_is_a_refusal_with_its_kind_logged_and_no_adb_call(ph, monkeypatch):
    """an OSError before activate (here an unreadable --proc at
    may-run) is written as refused, with its kind only, the status written and the device never called."""
    def boom(push: Any) -> None:
        push.step = "may-run"
        raise PermissionError("a path the Orin may not read")
    monkeypatch.setattr(ph.pi5.Push, "may_run", boom)
    assert ph.run() == 1
    assert ph.status()["result"] == "refused"
    assert ph.refusal() == ("may-run", "an error on the Orin (PermissionError)")
    assert not ph.fake.adb_rest()


def test_a_status_that_cannot_be_written_leaves_no_older_one(ph, capsys):
    """an earlier push's pi5-status.json never stands as this push's record."""
    (ph.state / "pi5-status.json").write_bytes(b'{"image_id":null,"payload":null,"result":"applied"}')
    (ph.state / ".pi5-status.json.tmp").mkdir()
    ph.armed.unlink()
    assert ph.run() == 1
    assert not (ph.state / "pi5-status.json").exists()
    assert "the status could not be written" in capsys.readouterr().err


def test_a_status_temp_file_that_is_a_link_is_not_followed(ph, capsys):
    """pi5-status.json goes through .pi5-status.json.tmp, opened without following a link: the file the link names
    stays as it was and the push, refused for another reason, ends with no status."""
    target = ph.tmp / "elsewhere"
    target.write_bytes(b"untouched")
    os.symlink(str(target), str(ph.state / ".pi5-status.json.tmp"))
    ph.armed.unlink()
    assert ph.run() == 1
    assert target.read_bytes() == b"untouched" and not (ph.state / "pi5-status.json").exists()
    assert "the status could not be written" in capsys.readouterr().err


def test_a_log_that_is_a_link_is_not_followed_and_the_push_is_refused_with_a_status(ph):
    """ota-pi5.jsonl is appended to without following a link: the file the link names stays as it was."""
    target = ph.tmp / "elsewhere"
    target.write_bytes(b"untouched")
    os.symlink(str(target), str(ph.state / "ota-pi5.jsonl"))
    assert ph.run() == 1
    assert target.read_bytes() == b"untouched"
    assert ph.status() == {"image_id": None, "payload": None, "result": "refused"} and ph.fake.calls == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is POSIX's")
@pytest.mark.parametrize("reader", [False, True])
def test_a_log_that_is_a_fifo_never_holds_the_push_and_is_refused_with_a_status(ph, reader):
    """With no reader the open itself fails, with one the log is no regular file: refused either way, nothing written to it."""
    os.mkfifo(str(ph.state / "ota-pi5.jsonl"))
    fd = os.open(str(ph.state / "ota-pi5.jsonl"), os.O_RDONLY | os.O_NONBLOCK) if reader else -1
    try:
        assert ph.run() == 1
        assert not reader or os.read(fd, 10) == b""
    finally:
        if reader:
            os.close(fd)
    assert ph.status() == {"image_id": None, "payload": None, "result": "refused"} and ph.fake.calls == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is POSIX's")
@pytest.mark.parametrize("name", ["payload.lst", "car_units_persist.sh"])
def test_a_payload_file_that_is_a_fifo_is_refused_and_not_waited_on(ph, name):
    (ph.payload / name).unlink()
    os.mkfifo(str(ph.payload / name))
    assert ph.run() == 1
    assert ph.refusal() == ("payload", "%s is not a regular file" % ("payload.lst" if name == "payload.lst" else "a listed file"))
    assert ph.fake.calls == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is POSIX's")
def test_a_statement_that_is_a_fifo_is_refused_and_not_waited_on(ph):
    ph.statement_file.unlink()
    os.mkfifo(str(ph.statement_file))
    assert ph.run() == 1
    assert ph.refusal()[0] == "statement" and ph.fake.calls == []


def test_every_connect_after_adb_root_failing_is_tried_five_times_and_the_push_goes_on(ph, pi5):
    """the device re-enumerates after `adb root`; the connects are ROOT_CONNECT_TRIES, none of them an error."""
    ph.fake.no_connect_after_root = True
    assert ph.run() == 0
    assert ph.fake.calls.count([ADB, "connect", SERIAL]) == 1 + pi5.ROOT_CONNECT_TRIES == 6
    rest = ph.fake.adb_rest()
    assert rest.index(["root"]) < rest.index(["wait-for-device"]) and ["shell", "id -u"] in rest


def test_a_failed_activate_is_rolled_back_and_refused(ph):
    """a stop or refusal inside activate may have left `pending`: the push runs rollback before it reports."""
    ph.fake.dev.fail["%s activate a %s" % (VERIFIER, FPX)] = 137
    assert ph.run() == 1
    sh = ph.fake.shells()
    assert sh.index("%s activate a %s" % (VERIFIER, FPX)) < sh.index(VERIFIER + " rollback")
    assert ph.refusal()[0] == "activate"
    assert ph.status()["result"] == "refused"
    assert not [s for s in sh if "ctl.restart" in s]


# --- confirmation and rollback ------------------------------------------------------------------------------------------

def test_the_marker_is_reset_before_the_restart_and_read_after_it(ph):
    assert ph.run() == 0
    sh = ph.fake.shells()
    i_reset = sh.index("setprop vendor.sdv.units_restored 0")
    i_restart = sh.index("setprop ctl.restart vendor.sdv_ota_launch")
    i_get = sh.index(TRIAL_Q)
    assert sh.index("%s activate a %s" % (VERIFIER, FPX)) < i_reset < i_restart < i_get


def test_without_the_marker_the_trial_is_rolled_back_after_60_s(ph):
    ph.fake.dev.marker_after_restart = "0"
    assert ph.run() == 1
    sh = ph.fake.shells()
    assert VERIFIER + " confirm" not in sh
    assert sh[-6:] == [VERIFIER + " rollback"] + STATE_READ + [SLOT_RESET, "setprop ctl.restart vendor.sdv_ota_launch"]
    assert ph.status()["result"] == "rolled-back"
    assert ph.fake.dev.links["current"] is None and ph.fake.dev.pending is None
    assert 60.0 <= ph.clock.t - 1000.0 <= 62.0
    assert [(e["ok"], e["reason"]) for e in ph.log() if e["event"] == "confirm"] == [(False, "no confirmation within 60 s")]


def test_a_marker_without_a_car_service_answer_is_rolled_back(ph):
    ph.fake.dev.rows_after_restart = set()
    ph.fake.dev.marker_after_restart = "1"
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert VERIFIER + " confirm" not in ph.fake.shells()


def test_a_late_marker_within_60_s_is_confirmed(ph):
    ph.fake.dev.marker_delay = 50.0
    assert ph.run() == 0
    assert ph.status()["result"] == "applied"
    assert ph.fake.shells()[-1] == VERIFIER + " confirm"
    assert 50.0 <= ph.clock.t - 1000.0 < 60.0


def test_a_marker_after_60_s_is_too_late(ph):
    ph.fake.dev.marker_delay = 61.0
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"


def test_the_marker_left_at_1_by_the_old_start_is_never_taken_as_confirmation(ph):
    """The tool resets the marker itself before the restart: a 1 left by the payload that ran before reads 0."""
    ph.fake.dev.marker = "1"
    ph.fake.dev.marker_after_restart = None
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"


def test_a_marker_reading_10_is_not_a_confirmation(ph):
    """only the exact value 1 confirms."""
    ph.fake.dev.marker_after_restart = "10"
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert VERIFIER + " confirm" not in ph.fake.shells()


def test_a_failed_confirm_rolls_back(ph):
    ph.fake.dev.fail[VERIFIER + " confirm"] = 1
    assert ph.run() == 1
    assert ph.fake.shells()[-6:] == [VERIFIER + " rollback"] + STATE_READ + [SLOT_RESET, "setprop ctl.restart vendor.sdv_ota_launch"]
    assert ph.status()["result"] == "rolled-back"


@pytest.mark.parametrize("rc", [255, 124], ids=["dropped", "timed out"])
def test_a_confirm_whose_answer_is_lost_is_applied_by_the_devices_state(ph, rc):
    """the confirm took effect and adb's answer did not come back: nothing is pending and current names the pushed slot."""
    ph.fake.dev.exit_over[VERIFIER + " confirm"] = rc
    assert ph.run() == 0
    sh = ph.fake.shells()
    assert sh[-4:] == [VERIFIER + " confirm"] + STATE_READ
    assert ph.status()["result"] == "applied" and ph.fake.dev.links["current"] == "a" and ph.fake.dev.restarts == 1
    assert [e["ok"] for e in ph.log() if e["event"] == "confirm"] == [False, True]


def test_a_log_that_fails_after_the_confirm_does_not_undo_it(ph):
    log = ph.state / "ota-pi5.jsonl"

    def break_log() -> None:
        log.unlink()
        log.mkdir()
    ph.fake.dev.hooks[VERIFIER + " confirm"] = break_log
    assert ph.run() == 0
    assert ph.status()["result"] == "applied" and VERIFIER + " rollback" not in ph.fake.shells()


@pytest.mark.parametrize("what", ["the link", "the state"])
def test_a_lost_confirm_whose_state_cannot_be_read_is_unreachable_and_not_known(ph, what):
    """never `rolled-back`: the slot is confirmed here, and the push has no way to read it."""
    dev = ph.fake.dev

    def lose() -> None:
        if what == "the link":
            dev.reachable = False
        else:
            dev.fail[CURRENT_Q] = 255
    dev.hooks[VERIFIER + " confirm"] = lose
    dev.exit_over[VERIFIER + " confirm"] = 255
    assert ph.run() == 1
    assert ph.status()["result"] == "unreachable" and dev.links["current"] == "a" and dev.pending is None
    step, reason = ph.refusal()
    assert step == "rollback" and "confirmed is not known" in reason, reason


def test_a_state_read_only_after_the_rollback_call_still_finds_the_confirm(ph):
    dev = ph.fake.dev
    dev.hooks[VERIFIER + " confirm"] = lambda: dev.fail.update({CURRENT_Q: 255})
    dev.hooks[VERIFIER + " rollback"] = lambda: dev.fail.pop(CURRENT_Q, None)
    dev.exit_over[VERIFIER + " confirm"] = 255
    assert ph.run() == 0
    assert ph.status()["result"] == "applied" and dev.links["current"] == "a"


def test_a_confirm_that_ends_between_the_read_and_the_rollback_is_applied(ph):
    """its answer timed out while it still ran: pending is read, it ends, and the rollback exits 0 with nothing to do."""
    dev = ph.fake.dev
    confirm = VERIFIER + " confirm"
    dev.fail[confirm] = 124

    def end() -> None:
        del dev.fail[confirm]
        dev.shell(confirm)
    dev.hooks[VERIFIER + " rollback"] = end
    assert ph.run() == 0
    assert VERIFIER + " rollback" in ph.fake.shells()
    assert ph.status()["result"] == "applied" and dev.links["current"] == "a" and dev.restarts == 1


@pytest.mark.parametrize("rollback_rc", [0, 1])
def test_a_state_read_by_another_user_than_root_is_not_known(ph, monkeypatch, rollback_rc):
    """the Pi 5 restarted after the confirm: adb's shell is no longer root, and both reads answer none for what it cannot see."""
    dev = ph.fake.dev
    real = dev.shell
    confirm = VERIFIER + " confirm"

    def shell(cmd: str) -> Tuple[int, str, str]:
        if not dev.root and cmd in (PENDING_Q, CURRENT_Q):
            return 0, "none\n", ""
        if not dev.root and cmd == VERIFIER + " rollback":
            return rollback_rc, "", ""
        rc, out, err = real(cmd)
        if cmd == confirm:
            dev.root = False
            return 255, "", ""
        return rc, out, err
    monkeypatch.setattr(dev, "shell", shell)
    assert ph.run() == 1
    assert ph.status()["result"] == "unreachable" and dev.links["current"] == "a"
    step, reason = ph.refusal()
    assert step == "rollback" and "confirmed is not known" in reason, reason


def test_a_rollback_whose_answer_is_lost_is_rolled_back_by_the_devices_state(ph):
    ph.fake.dev.marker_after_restart = "0"
    ph.fake.dev.exit_over[VERIFIER + " rollback"] = 255
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back" and ph.fake.dev.links["current"] is None
    assert ph.fake.shells()[-1] == "setprop ctl.restart vendor.sdv_ota_launch"


def test_a_rollback_that_fails_is_unreachable_and_says_the_launcher_rolls_back(ph):
    ph.fake.dev.marker_after_restart = "0"
    ph.fake.dev.fail[VERIFIER + " rollback"] = 255
    assert ph.run() == 1
    assert ph.status()["result"] == "unreachable"
    assert ph.refusal() == ("rollback", "the rollback could not be made (exit 255): the launcher rolls the unconfirmed "
                                        "trial back at its next start")


def test_a_failed_activate_is_refused_and_nothing_is_restarted(ph):
    ph.fake.dev.fail["%s activate a %s" % (VERIFIER, FPX)] = 1
    assert ph.run() == 1
    assert ph.refusal()[0] == "activate"
    assert not [s for s in ph.fake.shells() if "ctl.restart" in s]


# --- the confirmation rule ----------------------------------------------------------------------------------------------

def test_c1_marker_1_with_no_trial_is_never_confirmed(ph):
    """the launcher wrote no `trial` (it ran no trial start), so the marker's 1 is no confirmation: rolled back."""
    ph.fake.dev.writes_trial = False
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert VERIFIER + " confirm" not in ph.fake.shells()
    assert [(e["ok"], e["reason"]) for e in ph.log() if e["event"] == "confirm"] == [(False, "no confirmation within 60 s")]


def test_c2_trial_marker_1_and_the_pushed_slot_are_confirmed(ph):
    """trial, marker 1, the ran slot the pushed one and the row answering: applied."""
    ph.fake.dev.links["current"] = "a"
    assert ph.run() == 0
    assert ph.fake.dev.ran == "b" and ph.status()["result"] == "applied"


def test_c3_trial_with_the_marker_0_to_the_bound_is_rolled_back(ph):
    ph.fake.dev.marker_after_restart = "0"
    assert ph.run() == 1
    assert ph.fake.dev.trial is False and ph.status()["result"] == "rolled-back"
    assert ph.fake.shells().count(TRIAL_Q) >= 30


@pytest.mark.parametrize("ran", ["b", "vendor", "none"])
def test_c4_a_ran_slot_other_than_the_pushed_one_is_rolled_back(ph, ran):
    """the launcher fell back to `previous` (slot b) or the vendor copy: trial and marker 1, but another slot ran."""
    ph.fake.dev.ran_after_restart = ran
    assert ph.run() == 1
    assert ph.status()["result"] == "rolled-back"
    assert VERIFIER + " confirm" not in ph.fake.shells()


# --- the adb server and the route ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("state", [None, "exited", "created"])
def test_s1_no_running_adb_server_is_unreachable_with_no_adb_call(ph, state):
    ph.fake.server = state
    assert ph.run() == 1
    assert ph.refusal() == ("device", "no adb server container is running (sdv-aaos-adb): it is started apart from the push")
    assert ph.status()["result"] == "unreachable"
    assert ph.fake.adb_rest() == []


@pytest.mark.parametrize("what", ["wireless", "phy80211", "gateway", "no-route", "unknown-dev", "bridge-on-wireless",
                                  "type-naming-the-address"])
def test_s2_a_route_not_wired_and_on_link_is_refused_with_no_adb_call(ph, capsys, what):
    if what == "wireless":
        (ph.sys_net / "eth0" / "wireless").mkdir()
    elif what == "phy80211":
        (ph.sys_net / "eth0" / "phy80211").mkdir()
    elif what == "gateway":
        ph.fake.route = [dict(ROUTE[0], gateway="192.0.2.1")]
    elif what == "no-route":
        ph.fake.route = 2
    elif what == "unknown-dev":
        ph.fake.route = [dict(ROUTE[0], dev="wlan9")]
    elif what == "type-naming-the-address":                    # the one refusal that repeats a word of ip's answer
        ph.fake.route = [dict(ROUTE[0], type=HOST)]
    else:
        (ph.sys_net / "br0" / "brif").mkdir(parents=True)
        (ph.sys_net / "br0" / "brif" / "wlan0").mkdir()
        (ph.sys_net / "wlan0" / "wireless").mkdir(parents=True)
        ph.fake.route = [dict(ROUTE[0], dev="br0")]
    assert ph.run() == 1
    step, reason = ph.refusal()
    assert step == "device" and ph.status()["result"] == "refused"
    assert ph.fake.adb_rest() == []
    cap = capsys.readouterr()
    for text in (cap.out, cap.err, reason, (ph.state / "ota-pi5.jsonl").read_text(encoding="utf-8")):
        assert HOST not in text


def test_s3_a_wildcard_adb_port_listener_is_refused(ph):
    (ph.proc / "net").mkdir()
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    (ph.proc / "net" / "tcp").write_text(head + "   0: 00000000:13AD 00000000:0000 0A 00000000:00000000 00:00000000 "
                                         "00000000     0        0 1 1 0000000000000000 100 0 0 10 0\n", encoding="ascii")
    assert ph.run() == 1
    assert ph.refusal()[0] == "device" and "listens on port 5037 (0.0.0.0)" in ph.refusal()[1]
    assert ph.fake.adb_rest() == []


def test_s3_a_listener_on_an_address_of_this_host_is_refused_and_the_address_is_shown_nowhere(ph, capsys):
    (ph.proc / "net").mkdir()
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    (ph.proc / "net" / "tcp").write_text(head + "   0: 020200C0:13AD 00000000:0000 0A 00000000:00000000 00:00000000 "
                                         "00000000     0        0 1 1 0000000000000000 100 0 0 10 0\n", encoding="ascii")
    assert ph.run() == 1
    assert ph.refusal() == ("device", "something listens on port 5037 (an address of this host): the adb server "
                                      "listens on no TCP port, stop that one first")
    assert ph.status()["result"] == "refused" and ph.fake.adb_rest() == []
    cap = capsys.readouterr()
    files = [p.read_text(encoding="utf-8") for p in ph.state.iterdir()]
    assert len(files) >= 2                                     # the log and the status at least
    for text in [cap.out, cap.err] + files:
        assert "192.0.2.2" not in text and "020200C0" not in text


def _tcp_rows(ph: Push, *addrs: str) -> None:
    (ph.proc / "net").mkdir()
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    rows = "".join("   %d: %s:13AD 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1 1 0000000000000000 "
                   "100 0 0 10 0\n" % (i, a) for i, a in enumerate(addrs))
    (ph.proc / "net" / "tcp").write_text(head + rows, encoding="ascii")


def test_s3_listeners_are_named_once_each_and_in_order(ph):
    """192.0.2.2 and 192.0.2.3 are two listeners of this host, named once; 0.0.0.0 sorts before the text."""
    _tcp_rows(ph, "020200C0", "00000000", "030200C0")
    assert ph.run() == 1
    assert ph.refusal() == ("device", "something listens on port 5037 (0.0.0.0, an address of this host): "
                                      "the adb server listens on no TCP port, stop that one first")
    assert ph.fake.adb_rest() == []


def test_a_measurement_marker_that_is_a_dangling_link_still_refuses(ph):
    """the marker's existence is asked of the link itself, never of what it points at."""
    ph.measurement.symlink_to(ph.tmp / "nowhere")
    assert ph.run() == 1
    assert ph.refusal() == ("may-run", "a measurement session is marked")
    assert ph.fake.adb_rest() == []


def test_s3_a_loopback_listener_is_refused_too(ph):
    (ph.proc / "net").mkdir()
    head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    (ph.proc / "net" / "tcp").write_text(head + "   0: 0100007F:13AD 00000000:0000 0A 00000000:00000000 00:00000000 "
                                         "00000000     0        0 1 1 0000000000000000 100 0 0 10 0\n", encoding="ascii")
    assert ph.run() == 1
    assert ph.refusal()[0] == "device" and "listens on port 5037 (loopback)" in ph.refusal()[1]
    assert ph.fake.adb_rest() == []


def test_s4_a_launch_refusal_is_a_stop_at_device_with_the_serial_and_address_taken_out(ph, pi5, monkeypatch):
    vo = pi5.vhal_orin()

    def refuse(run: Any, ip: str, addr: str, sys_net: Any) -> str:
        raise vo.LaunchRefused("the route to %s (%s) is not understood" % (SERIAL, addr))
    monkeypatch.setattr(vo, "route_device", refuse)
    assert ph.run() == 1
    step, reason = ph.refusal()
    assert step == "device" and "is not understood" in reason
    assert SERIAL not in reason and HOST not in reason
    assert ph.fake.adb_rest() == []


def test_s5_a_server_query_that_fails_is_named_by_its_exit_status_only(ph, capsys):
    """docker's own message (here naming an address) never reaches the refusal, the log or the output."""
    ph.fake.server_ps_rc = 1
    assert ph.run() == 1
    assert ph.refusal() == ("device", "docker ps failed (exit 1)")
    assert ph.status()["result"] == "refused" and ph.fake.adb_rest() == []
    cap = capsys.readouterr()
    for text in (cap.out, cap.err, (ph.state / "ota-pi5.jsonl").read_text(encoding="utf-8")):
        assert "192.0.2.77" not in text and "error during connect" not in text


def test_s6_a_server_from_another_image_than_the_pinned_one_is_refused_with_no_adb_call(ph):
    """vhal_orin reuses only a server from the adb image's pin; the push holds it to the same."""
    ph.fake.server_image = "sha256:" + "7" * 64
    assert ph.run() == 1
    assert ph.refusal() == ("device", "the adb server found running is not the pinned adb image (sdv-aaos-adb)")
    assert ph.status()["result"] == "refused" and ph.fake.adb_rest() == []


def test_s6_with_the_adb_images_pin_unset_the_push_is_refused_with_no_adb_call(ph, pi5, monkeypatch):
    """adb_image.json as it stands in the tree (image.id unset until the adb image is built) refuses, as vhal_orin does."""
    ai = pi5.vhal_orin().ai

    def unset(*a: Any, **kw: Any) -> Any:
        raise ai.PinError("adb_image.json is refused: image.id is unset")
    monkeypatch.setattr(ai, "image_pin", unset)
    assert ph.run() == 1
    assert ph.refusal() == ("device", "the adb image's pin is unset or out of its form (adb_image.json): the server found "
                                      "cannot be checked")
    assert ph.status()["result"] == "refused" and ph.fake.adb_rest() == []


# --- the lock -----------------------------------------------------------------------------------------------------------

def _hold(path: Path) -> int:
    import fcntl
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_k1_a_second_push_while_the_lock_is_held_is_refused_with_no_adb_call(ph):
    first = b'{"image_id":null,"payload":null,"result":"applied"}'
    (ph.state / "pi5-status.json").write_bytes(first)
    fd = _hold(ph.state / "ota-pi5.lock")
    try:
        assert ph.run() == 1
    finally:
        os.close(fd)
    assert ph.fake.calls == []
    assert (ph.state / "pi5-status.json").read_bytes() == first
    assert ph.refusal() == ("lock", "another push holds the lock ota-pi5.lock")
    assert ph.run() == 0                                            # released: the next push runs


def test_k1_the_lock_is_held_while_the_push_runs(ph, pi5):
    seen: List[Any] = []

    def probe() -> None:
        try:
            os.close(pi5.take_lock(ph.state))
            seen.append("free")
        except pi5.Stop as exc:
            seen.append(exc.step)
    ph.fake.on_first_adb = probe
    assert ph.run() == 0
    assert seen == ["lock"]


def test_k2_a_lock_path_that_is_a_link_is_refused(ph):
    target = ph.tmp / "elsewhere"
    target.write_bytes(b"")
    os.symlink(str(target), str(ph.state / "ota-pi5.lock"))
    assert ph.run() == 1
    assert ph.refusal()[0] == "lock"
    assert ph.fake.calls == [] and not (ph.state / "pi5-status.json").exists()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a FIFO is POSIX's")
def test_k2_a_lock_path_that_is_a_fifo_is_refused(ph):
    os.mkfifo(str(ph.state / "ota-pi5.lock"))
    assert ph.run() == 1
    assert ph.refusal()[0] == "lock"
    assert ph.fake.calls == [] and not (ph.state / "pi5-status.json").exists()


@pytest.mark.parametrize("what", ["link", "fifo", "directory"])
def test_k2_an_unusable_lock_leaves_an_earlier_pushs_status_as_it_was(ph, what):
    """the lock comes before the earlier status is removed, so a push refused at the lock touches no status."""
    first = b'{"image_id":null,"payload":null,"result":"applied"}'
    (ph.state / "pi5-status.json").write_bytes(first)
    lock = ph.state / "ota-pi5.lock"
    if what == "link":
        (ph.tmp / "elsewhere").write_bytes(b"")
        os.symlink(str(ph.tmp / "elsewhere"), str(lock))
    elif what == "fifo":
        os.mkfifo(str(lock))
    else:
        lock.mkdir()
    assert ph.run() == 1
    assert ph.refusal()[0] == "lock" and ph.fake.calls == []
    assert (ph.state / "pi5-status.json").read_bytes() == first


def test_an_earlier_status_that_cannot_be_removed_ends_the_push_with_no_call_and_no_result(ph, capsys):
    """the earlier pi5-status.json is here a directory, which no unlink removes."""
    (ph.state / "pi5-status.json").mkdir()
    assert ph.run() == 1
    assert capsys.readouterr().err == ("ota_pi5: the status could not be written (IsADirectoryError): no result is "
                                       "recorded\n")
    assert ph.fake.calls == [] and (ph.state / "pi5-status.json").is_dir()


# --- `previous` before a refill -----------------------------------------------------------------------------------------

def test_p1_previous_naming_the_slot_to_empty_is_dropped_and_synced_first(ph):
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.files["b"] = {"keep": b"the running slot"}
    assert ph.run() == 0
    sh = ph.fake.shells()
    assert sh.index(PREVIOUS_Q) < sh.index(PREVIOUS_DROP) < sh.index("rm -rf /data/vendor/sdv-ota/a && mkdir -p /data/vendor/sdv-ota/a")
    assert dev.links == {"current": "a", "previous": "b"}


def test_p1_a_refused_activate_after_the_drop_leaves_no_previous_naming_the_refilled_slot(ph):
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.fail["%s activate a %s" % (VERIFIER, FPX)] = 1
    assert ph.run() == 1
    assert dev.links == {"current": "b", "previous": None}


def test_p2_previous_naming_the_other_slot_is_kept(ph):
    dev = ph.fake.dev
    dev.links = {"current": None, "previous": "b"}
    assert ph.run() == 0
    assert PREVIOUS_DROP not in ph.fake.shells()
    assert dev.links["previous"] == "b"


@pytest.mark.parametrize("which", ["readlink", "drop"])
def test_p1_a_previous_link_that_cannot_be_read_or_dropped_stops_the_push_before_the_slot_is_emptied(ph, which):
    """the two error branches of the `previous` rule: a push that went on past either could leave `previous` naming a refilled slot."""
    dev = ph.fake.dev
    dev.links = {"current": "b", "previous": "a"}
    dev.fail[PREVIOUS_Q if which == "readlink" else PREVIOUS_DROP] = 1
    assert ph.run() == 1
    assert ph.refusal()[0] == "push"
    assert not [r for r in ph.fake.adb_rest() if "rm -rf" in " ".join(r)] and not ph.fake.writes()
    assert ph.status()["result"] == "refused"
    assert dev.links == {"current": "b", "previous": "a"}


# --- the gate as ota-lite's module function -----------------------------------------------------------------------------

def test_the_push_calls_ota_lites_gate_function(ph, pi5, monkeypatch):
    seen: List[Any] = []
    real = pi5.ota_lite.gate_armed_and_parked

    def spy(armed_marker: Any, *rest: Any, **kw: Any) -> None:
        seen.append(str(armed_marker))
        real(armed_marker, *rest, **kw)
    monkeypatch.setattr(pi5.ota_lite, "gate_armed_and_parked", spy)
    assert ph.run() == 0
    assert seen == [str(ph.armed)]
    assert not hasattr(pi5, "_Gate")


# --- a device that drops, an odd pending state, links as inputs ---------------------------------------------------------

def test_a_refused_activate_on_a_device_that_dropped_is_unreachable(ph):
    """activate fails because the device went away: the rollback fails too, get-state no longer answers device."""
    dev = ph.fake.dev
    cmd = "%s activate a %s" % (VERIFIER, FPX)

    def drop() -> None:
        dev.reachable = False
    dev.hooks[cmd] = drop
    dev.fail[cmd] = 255
    assert ph.run() == 1
    assert ph.status()["result"] == "unreachable"
    assert ph.refusal()[0] == "activate"


def test_an_unknown_pending_answer_is_refused_at_slot_and_nothing_is_written(ph):
    """neither `pending` nor `none`: refused, no slot chosen, nothing emptied or written."""
    ph.fake.dev.pending_answer = "garbage\n"
    assert ph.run() == 1
    assert ph.refusal() == ("slot", "the device's answer on a pending trial is neither pending nor none")
    assert not ph.fake.writes() and CURRENT_Q not in ph.fake.shells()


@pytest.mark.parametrize("which", ["json", "sig"])
def test_a_statement_or_signature_path_that_is_a_link_is_refused(ph, which):
    """the CLI reads its two files without following a link."""
    real = ph.statement_file if which == "json" else ph.statement_file.with_suffix(".sig")
    moved = ph.tmp / ("moved." + which)
    real.rename(moved)
    os.symlink(str(moved), str(real))
    assert ph.run() == 1
    assert ph.refusal()[0] == "statement"
    assert ph.fake.calls == []


# --- the serial file ----------------------------------------------------------------------------------------------------

def _serial_file(ph: Push, body: bytes = (SERIAL + "\n").encode("ascii"), mode: int = 0o600) -> Path:
    p = ph.tmp / "pi5-serial"
    p.write_bytes(body)
    os.chmod(str(p), mode)
    return p


def test_a_push_by_the_serial_file_reads_it_and_never_writes_the_value(ph, pi5, capsys):
    f = _serial_file(ph)
    argv = ph.argv()
    i = argv.index("--serial")
    argv[i:i + 2] = ["--serial-file", str(f)]
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 0
    assert [ADB, "connect", SERIAL] in ph.fake.calls
    cap = capsys.readouterr()
    for text in (cap.out, cap.err):
        assert HOST not in text
    for p in ph.state.rglob("*"):
        if p.is_file():
            assert HOST.encode() not in p.read_bytes(), p.name


@pytest.mark.parametrize("extra", [[], ["--serial", SERIAL]], ids=["neither", "both"])
def test_exactly_one_of_serial_and_serial_file_is_a_usage_rule(ph, pi5, capsys, extra):
    argv = ph.argv()
    i = argv.index("--serial")
    del argv[i:i + 2]
    if extra:
        argv += ["--serial-file", str(_serial_file(ph))] + extra
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 2
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []
    assert HOST not in capsys.readouterr().err


def test_a_bad_serial_file_is_refused_with_a_status_and_no_adb_call(ph, pi5, capsys):
    f = _serial_file(ph, mode=0o640)
    argv = ph.argv()
    i = argv.index("--serial")
    argv[i:i + 2] = ["--serial-file", str(f)]
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 1
    assert ph.refusal()[0] == "serial" and ph.status()["result"] == "refused"
    assert ph.fake.calls == []
    assert HOST not in capsys.readouterr().err


def test_the_serial_is_read_before_the_statement_is_checked(ph, pi5, capsys):
    """step 0 (the serial) comes before the Orin's own checks: a bad serial file and a statement the manifest
    refuses end at `serial`."""
    ph.write_manifest(test_key=False)
    f = _serial_file(ph, mode=0o640)
    argv = ph.argv()
    i = argv.index("--serial")
    argv[i:i + 2] = ["--serial-file", str(f)]
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 1
    assert ph.refusal()[0] == "serial"
    assert ph.fake.calls == []


@pytest.mark.parametrize("what", ["a link", "group bit", "other bit", "two lines", "no port", "a host name", "a directory",
                                  "missing", "empty", "over the bound", "a trailing empty line", "a FIFO", "inside the repo",
                                  "a port with a leading zero", "an octet with a leading zero"])
def test_a_serial_file_outside_its_form_ends_the_push_at_serial(ph, pi5, what):
    """test_sdv_ota.py's cases of read_serial_file, through the whole push."""
    body = {"two lines": SERIAL + "\n" + SERIAL + "\n", "no port": HOST + "\n", "a host name": "pi5.invalid:5555\n",
            "empty": "", "over the bound": SERIAL + " " * 200 + "\n", "a trailing empty line": SERIAL + "\n\n",
            "a port with a leading zero": HOST + ":05555\n", "an octet with a leading zero": "192.0.2.010:5555\n"}
    f = _serial_file(ph, body.get(what, SERIAL + "\n").encode("ascii"), {"group bit": 0o640, "other bit": 0o604}.get(what, 0o600))
    if what in ("a link", "a directory", "missing", "a FIFO"):
        f.rename(ph.tmp / "real-serial")
        if what == "a link":
            os.symlink(str(ph.tmp / "real-serial"), str(f))
        elif what == "a directory":
            f.mkdir(mode=0o700)
        elif what == "a FIFO":
            os.mkfifo(str(f), 0o600)
    path = OTA_DIR / "pi5-serial" if what == "inside the repo" else f      # names no file: refused by where it is
    argv = ph.argv()
    i = argv.index("--serial")
    argv[i:i + 2] = ["--serial-file", str(path)]
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 1
    assert ph.refusal()[0] == "serial" and ph.fake.calls == []
    assert ph.status() == {"image_id": None, "payload": None, "result": "refused"}


def test_a_bad_serial_file_comes_before_a_statement_that_does_not_verify(ph, pi5):
    """the order with both inputs bad (the statement signed by another key)."""
    ph.put(ph.statement(), key=ph.other_key)
    argv = ph.argv()
    i = argv.index("--serial")
    argv[i:i + 2] = ["--serial-file", str(_serial_file(ph, mode=0o640))]
    assert pi5.main(argv, run=ph.fake, source_factory=lambda: ph.source, clock=ph.clock, sleep=ph.clock.sleep) == 1
    assert ph.refusal()[0] == "serial" and ph.fake.calls == []


OUTSIDE_THE_FORMAT = [
    ("an extra key", lambda st: dict(st, extra=1)), ("a key missing", lambda st: {k: v for k, v in st.items() if k != "app"}),
    ("a string sequence", lambda st: dict(st, sequence="1")), ("another statement id", lambda st: dict(st, statement="x/1")),
    ("a short companion", lambda st: dict(st, companions=["sha256:77"])), ("a bad time", lambda st: dict(st, not_after="never")),
    ("not-a-number", b'{"a":NaN}'), ("an integer outside int64", b'{"a":' + str(2 ** 70).encode() + b"}"),
    ("a lone surrogate", b'{"a":"\\ud800"}'), ("a list", b"[1]"), ("a duplicate key", b'{"a":1,"a":2}'),
]


@pytest.mark.parametrize("what,edit", OUTSIDE_THE_FORMAT, ids=[w for w, _e in OUTSIDE_THE_FORMAT])
def test_a_statement_outside_the_format_ends_the_push_at_statement(ph, what, edit):
    """a signed statement the format refuses, through the whole push. The lockstep holds the C++ to the exit, the
    step and the status here, not to the reason's text."""
    data = edit if isinstance(edit, bytes) else ph.rel.canonical(edit(ph.statement()))
    ph.statement_file.write_bytes(data)
    ph.statement_file.with_suffix(".sig").write_bytes(ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp)))
    assert ph.run() == 1
    assert ph.refusal()[0] == "statement" and ph.fake.calls == []
    assert ph.status()["result"] == "refused"


# (what, old, new): one place of the canonical statement changed so that it is no JSON, each where a reader that went on
# after a fault would still end well. The Pi 5's verifier is held to the same eight (test_sdv_ota_pi5_device.py).
A_BYTE_OFF = [
    ("array-opens-with-a-comma", b'["s42"]', b'[,"s42"]'),
    ("inner-array-ends-with-a-comma-and-the-outer-is-not-closed", b'"1.3.0"}', b'"1.3.0","zz":[[1,]}'),
    ("companions-end-with-a-comma", b'"],"compat"', b'",],"compat"'),
    ("companions-not-closed", b'"],"compat"', b'",,"compat"'),
    ("object-not-closed", b'"},"host_role"', b'",,"host_role"'),
    ("string-ends-in-a-backslash", b'"1.3.0"}', b'"1.3.\\"}'),
    ("inner-array-not-closed", b'"1.3.0"}', b'"1.3.0","zz":[[1,[2]],{"k":[true,false,null}]}'),
    ("inner-object-not-closed", b'"1.3.0"}', b'"1.3.0","zz":[[1,[2]],{"k":[true,false,null]]}'),
]


@pytest.mark.parametrize("what,old,new", A_BYTE_OFF, ids=[w for w, _o, _n in A_BYTE_OFF])
def test_a_signed_statement_a_byte_off_its_json_ends_the_push_at_statement(ph, what, old, new):
    """The lockstep holds the C++ to the exit, the step and the status here, not to the reason's text."""
    good = ph.rel.canonical(ph.statement())
    assert good.count(old) == 1
    data = good.replace(old, new)
    ph.statement_file.write_bytes(data)
    ph.statement_file.with_suffix(".sig").write_bytes(ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp)))
    assert ph.run() == 1
    assert ph.refusal()[0] == "statement" and ph.fake.calls == []
    assert ph.status()["result"] == "refused"


def test_a_docker_command_of_several_words_is_split_for_both_queries(ph, pi5):
    """--docker is shlex-split: the tap's `docker ps` and the adb server's queries all carry its words."""
    seen: List[List[str]] = []

    def run(argv: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
        a = list(argv)
        if a[0] == DOCKER:
            seen.append(a)
            assert a[1:3] == ["--context", "x"], a
            a = [DOCKER] + a[3:]
        return ph.fake(a, timeout, data)
    assert pi5.main(ph.argv(**{"--docker": DOCKER + " --context x"}), run=run, source_factory=lambda: ph.source,
                    clock=ph.clock, sleep=ph.clock.sleep) == 0
    rests = [a[3:] for a in seen]
    assert ["ps", "-q", "--no-trunc", "--filter", "label=sdv.aaos.tap"] in rests and SERVER_PS in rests
    assert ["container", "inspect", "-f", "{{.Image}}", SERVER_ID] in rests


# --- the leak rule ------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("case", ["applied", "verify-refused", "verify-bare-address", "unreachable", "push-failed",
                                  "rolled-back", "rollback-failed"])
def test_the_serial_the_address_and_the_fingerprint_are_in_no_file_and_no_output(ph, capsys, case):
    dev = ph.fake.dev
    if case == "verify-refused":
        dev.verify_rc = 1
        dev.verify_err = "error: device '%s' gave up near %s; fingerprint %s\n" % (SERIAL, HOST, FP)
    elif case == "verify-bare-address":
        # the verifier's own form with the address in it: only the scrub's replacement keeps it out
        dev.verify_rc = 1
        dev.verify_err = "sdv-ota-verify: refused near %s\n" % HOST
    elif case == "unreachable":
        dev.reachable = False
    elif case == "push-failed":
        dev.fail["rm -rf /data/vendor/sdv-ota/a && mkdir -p /data/vendor/sdv-ota/a"] = 1
    elif case == "rolled-back":
        dev.marker_after_restart = "0"
    elif case == "rollback-failed":
        dev.marker_after_restart = "0"
        dev.fail[VERIFIER + " rollback"] = 1
    ph.run()
    cap = capsys.readouterr()
    for text in (cap.out, cap.err):
        assert HOST not in text and FP not in text and PREFIX not in text
    for p in ph.state.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            assert HOST.encode() not in data and FP.encode() not in data and PREFIX.encode() not in data, p.name


# --- the command line ---------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("over", [
    {"--serial": "pi5.invalid:5555"}, {"--serial": "192.0.2.10"}, {"--serial": "192.0.2.10:0"},
    {"--serial": "192.0.2.10:70000"}, {"--serial": "emulator-5554"},
    {"--serial": "192.0.2.10:05555"}, {"--serial": "192.0.2.010:5555"},        # no leading zero in a port or an octet
])
def test_a_serial_that_is_not_an_ipv4_host_and_port_is_a_usage_error(ph, over, capsys):
    assert ph.run(**over) == 2
    assert list(ph.state.iterdir()) == []
    assert ph.fake.calls == []
    assert over["--serial"] not in capsys.readouterr().err


@pytest.mark.parametrize("extra", [
    ["--seriel", SERIAL], [SERIAL], ["--payl", SERIAL], ["--statement"], ["--proc"], ["--arch", SERIAL, "--nonsense"],
], ids=["misspelt-option", "stray-word", "abbreviated-option", "option-without-value", "proc-without-value",
        "unknown-after-serial"])
def test_a_command_line_that_does_not_parse_repeats_no_value(ph, capsys, extra):
    """argparse's own error line echoes arguments; the tool answers with a fixed text instead, exit 2."""
    assert ph.run(*extra) == 2
    cap = capsys.readouterr()
    for text in (cap.out, cap.err):
        assert SERIAL not in text and HOST not in text, text
    assert cap.err == "ota_pi5: usage: the command line does not parse: see --help\n"
    assert list(ph.state.iterdir()) == [] and ph.fake.calls == []


def test_a_state_directory_inside_the_repo_or_missing_is_a_usage_error(ph):
    assert ph.run(**{"--state": str(OTA_DIR)}) == 2
    assert ph.run(**{"--state": str(ph.tmp / "missing")}) == 2
    assert not (OTA_DIR / "pi5-status.json").exists() and not (OTA_DIR / "ota-pi5.jsonl").exists()
    assert ph.fake.calls == []


def test_a_state_directory_under_var_lib_is_a_usage_error(ph):
    """a state directory under /var/lib is refused; a link to it is read as the directory it names."""
    if not os.path.isdir("/var/lib"):
        pytest.skip("no /var/lib")
    sub = next((e.path for e in os.scandir("/var/lib") if e.is_dir(follow_symlinks=False)), None)
    link = ph.tmp / "state-link"
    os.symlink("/var/lib", str(link))
    states = ["/var/lib", str(link)] + ([sub] if sub else [])
    for state in states:
        assert ph.run(**{"--state": state}) == 2, state
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []


def test_a_statement_not_named_json_is_a_usage_error(ph):
    other = ph.tmp / "statement.txt"
    other.write_bytes(ph.statement_file.read_bytes())
    assert ph.run(**{"--statement": str(other)}) == 2
    assert ph.fake.calls == []


def test_every_adb_call_but_connect_names_the_serial_and_none_installs_anything(ph):
    assert ph.run() == 0
    for c in ph.fake.calls:
        if c[0] != ADB:
            continue
        assert c[1:3] == ["-s", SERIAL] or c[1:] == ["connect", SERIAL]
        assert not {"install", "uninstall", "reboot", "remount", "disable-verity", "sideload"} & set(c)


def test_the_defaults_and_the_design_values(pi5):
    assert pi5.CONFIRM_S == 60.0
    assert pi5.SERVICE == "vendor.sdv_ota_launch"
    assert pi5.MARKER == "vendor.sdv.units_restored"
    assert pi5.VERIFIER == VERIFIER
    assert pi5.DEVICE_ROOT == "/data/vendor/sdv-ota"
    assert pi5.STATUS_FILE == "pi5-status.json"
    assert pi5.RESULTS == ("applied", "rolled-back", "refused", "unreachable")
    a = pi5.build_parser().parse_args(["push", "--statement", "s.json", "--payload", "p", "--serial", SERIAL, "--adb", ADB,
                                       "--state", "d", "--manifest", "m"])
    assert (a.host_role, a.arch, a.armed_marker, a.measurement_marker, a.docker, a.proc, a.kuksa) == (
        "orin", "arm64", "/run/sdv-local/ota-armed", "/run/sdv-local/measurement", "docker", "/proc", "127.0.0.1:55555")
    assert a.time_state == pi5.ota_lite.TIME_STATE_FILE == "/run/sdv-time/state"
    assert 'time_state = "/run/sdv-time/state";' in (CPP_DIR / "otapi5" / "sdv_ota_pi5.cpp").read_text(encoding="utf-8")
    assert (a.ip, a.sys_net, a.serial_file) == ("ip", "/sys/class/net", None)
    assert (pi5.LOCK_FILE, pi5.SLOT_PROP, pi5.TRIAL_QUERY) == ("ota-pi5.lock", "vendor.sdv.ota_slot", TRIAL_Q)


def _cpp_constants(*names: str) -> Dict[str, float]:
    """The named constants of sdv_ota_pi5.cpp, read from its text."""
    text = (CPP_DIR / "otapi5" / "sdv_ota_pi5.cpp").read_text(encoding="utf-8")
    out = {}
    for name in names:
        [value] = re.findall(r"^const [a-z0-9_:]+ %s = ([0-9.]+)(?:LL)?;" % name, text, re.M)
        out[name] = float(value)
    return out


def test_cppc_the_binarys_bounds_and_design_values_are_the_references(pi5):
    """The lockstep compares no call's time bound (the fakes answer at once): each is held here, text against module."""
    kuksa = (OTA_DIR / "ota_kuksa.py").read_text(encoding="utf-8")
    [rpc] = re.findall(r"^RPC_TIMEOUT_S = ([0-9.]+)", kuksa, re.M)
    [mark] = re.findall(r"^MARK_MAX_AGE_S = ([0-9.]+)", kuksa, re.M)
    [ages] = [ast.literal_eval(n.value) for n in ast.parse(kuksa).body
              if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "MAX_AGE_S" and n.value is not None]
    want = {"CONFIRM_NS": pi5.CONFIRM_S * 1e9, "CONFIRM_POLL_NS": pi5.CONFIRM_POLL_S * 1e9, "CONFIRM_S": pi5.CONFIRM_S,
            "ADB_CALL_S": pi5.ADB_CALL_S, "ADB_PUSH_S": pi5.ADB_PUSH_S, "ROOT_WAIT_S": pi5.ROOT_WAIT_S,
            "ROOT_CONNECT_TRIES": pi5.ROOT_CONNECT_TRIES, "ROOT_CONNECT_GAP_NS": pi5.ROOT_CONNECT_GAP_S * 1e9,
            "QUERY_S": pi5.QUERY_S, "RPC_TIMEOUT_S": float(rpc), "REASON_MAX": pi5.REASON_MAX,
            "SERIAL_FILE_MAX": pi5.SERIAL_FILE_MAX, "VALUE_MAX_AGE_NS": ages[pi5.ota_lite.SPEED_LEAF] * 1e9, "MARK_MAX_AGE_NS": float(mark) * 1e9}
    assert _cpp_constants(*want) == want


# --- the README -----------------------------------------------------------------------------------------------------------

README_FACTS = [
    "## The Pi 5's payload and its push",
    "pi5_payload.py build --out OUT --run NAME --fingerprint PREFIX [--vhal 0xNNNNNNNN]... FILE...",
    "ota_pi5.py push --statement FILE --payload DIR (--serial HOST:PORT | --serial-file F) --adb PATH --state DIR "
    "--manifest M",
    "The companion digest is the sha256 of `payload.lst`'s bytes",
    "`sdv-pi5-payload/1`",
    "`/vendor/bin/sdv-ota-verify`",
    "`verify SLOT FINGERPRINT`",
    "`activate SLOT FINGERPRINT NOW`",
    "`rename(2)`",
    "`vendor.sdv.units_restored`",
    "each option and its value are two words, but for `--after-reset`, which has none (no `--option=value`",
    "`pi5-status.json`",
    "ota-lite's status file keeps its three keys",
    "An order or an expiry that holds against root on the Pi 5",
    "The manifest's `pi5` section names the serial file, the adb, the payload directory and the push binary with its "
    "sha256", "the manifest holds no LAN address",
    "The push is the C++ binary `sdv-ota-pi5`", "`ota_pi5.py` stays its reference and is never deployed",
    "`sdv-ota-pi5-handover/1 <len S> <len G> <sha256 of S>\\n`",
    "ota-lite pushes the Pi 5's payload after the record's status is written",
    "ota-lite never pushes again on its own",
    "Nothing in the push starts the `sdv-aaos-adb` container",
    "`ota-pi5.lock`",
    "a refused or unreachable push leaves the Orin's applied image as it is",
    # the two limits; the stdin form and what is not checked about it; the drop; the measurement marker
    "NOW is the Orin's checked time: the Pi 5's own clock is set once per start or not at all, so it is never asked",
    "A record removed or lowered is seen at the next push, not before.",
    "Which slot the launcher ran: `applied` means `trial` existed, the marker read 1, `vendor.sdv.ota_slot` named the "
    "pushed slot and `car_service` answered after the restart, not that the slot's restore was correct",
    "each file as `adb shell -T 'cat > PATH'` with the bytes the Orin checked on stdin",
    "Not checked: that `adb shell -T` through `orin-adb`'s `docker exec -i` carries a file's bytes",
    "A write that fails is `unreachable` when `adb get-state` then no longer answers `device`, else `refused`.",
    "then `sync`, so a power cut after the confirm finds the files whole.",
    "no measurement session marked (ota-lite's measurement marker)",
    "a `pending` left by an earlier push (one that ended `unreachable`, or a stop) is rolled back and the launcher "
    "restarted first",
    "`rollback` moves `current` only when it names the pending slot",
    # the server's start, the by-hand push, the serial file, an error, the pin, the wait
    "`vhal_orin.py` has no server-only start: its one command starts the server, the sink and the tap together",
    "the run on the device starts the server apart from `vhal_orin.py`'s launcher, by the `docker run` line of its docstring "
    "with the adb image's pinned ID",
    "authorises that server's fresh adb key on the Pi 5, and keeps the bridge (`vhal_orin.py`) stopped from before the "
    "record until `pi5-status.json` is written",
    "run as root with ota-lite's own `--state`, so the lock and `pi5-status.json` are the push's",
    "The serial file is its owner's only (0600: no group or other bit; the owner is not checked",
    "outside the repo (it holds a LAN address: a serial file inside the repo is refused)",
    "before `activate` an `OSError` (an unreadable `--proc`, a log write that fails) is `refused` and any other error "
    "is raised to the caller (under the hook, `pi5-error`); after `activate` any error is a rollback",
    "from the adb image's pinned ID in `adb_image.json`",
    "`vendor.sdv.ota_slot` set to `none` before that restart and polled (every 2 s, within 60 s) until the launcher "
    "names the slot it exec'd",
    # the launcher's start still to come, before the pending check
    "Then, on every push, `vendor.sdv.ota_slot` is polled (as below) until the launcher names the slot it exec'd, so a "
    "launcher start still to come after the boot or after an earlier push's closing restart (whose rollback sets it to "
    "`none`) is past its pending check before the push reads `pending`.",
    "Otherwise `rollback`, `vendor.sdv.ota_slot` set to `none` and a restart.",
]


@pytest.mark.parametrize("fact", README_FACTS)
def test_the_readme_states(fact):
    assert fact in " ".join(README.read_text(encoding="utf-8").split())


def test_the_serial_file_is_never_called_root_only(pi5):
    """the code checks that no group or other bit is set, not the owner; no text promises more."""
    readme = " ".join(README.read_text(encoding="utf-8").split())
    assert "The serial file is root-only" not in readme
    schema = json.loads((OTA_DIR / "manifest.schema.json").read_text(encoding="utf-8"))
    assert "root-only" not in schema["$defs"]["pi5"]["description"]
    assert "root-only" not in pi5.build_parser().format_help() + (pi5.__doc__ or "") + (pi5.read_serial_file.__doc__ or "")
    sub = pi5.build_parser()._subparsers._group_actions[0].choices["push"]
    assert "root-only" not in sub.format_help()


# --- the C++ checks of sdv-ota-pi5 held to the Python's (otapi5_vectors) ------------------------------------------------

CPP_DIR = Path(__file__).resolve().parents[1] / "sdv" / "cpp"
SDVCPP_REQUIRED = os.environ.get("SDVCPP_REQUIRED") == "1"


def _skip_or_fail(why: str) -> None:
    """Under SDVCPP_REQUIRED=1 a missing binary is a failure, never a skip."""
    if SDVCPP_REQUIRED:
        pytest.fail(why)
    pytest.skip(why)


def _cpp_build_image() -> Any:
    """sdv/cpp/build_image.py, loaded by path under a name of this file's own: sdv/bridge and others have a build_image.py
    too, and their tests import it by its bare name in the same process."""
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_cppc", str(CPP_DIR / "build_image.py"))
    assert spec is not None and spec.loader is not None
    bi = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(bi)
    finally:
        sys.dont_write_bytecode = saved
    return bi


def test_cppc_the_build_tool_loaded_is_sdv_cpps_whatever_holds_its_bare_name(monkeypatch):
    """The suite may run several test files in one process: test_sdv_arm64.py and test_sdv_bridge_sources.py import
    sdv/bridge's build_image by name when they are collected. The stand-in here is such a module, with none of the C++ tool's names."""
    other = types.ModuleType("build_image")
    monkeypatch.setitem(sys.modules, "build_image", other)
    path = list(sys.path)
    bi = _cpp_build_image()
    assert bi is not other and Path(bi.__file__) == CPP_DIR / "build_image.py"
    assert re.fullmatch("[0-9a-f]{64}", bi.sources_sha256("sdv-ota-pi5"))
    assert sys.modules["build_image"] is other and sys.path == path      # and the other tests' module stays theirs
    body = re.search(r"\ndef otapi5\(\).*?\n\n\n", Path(__file__).read_text(encoding="utf-8"), re.S)
    assert body is not None                                              # and the fixture takes it from the helper
    assert "import_module" not in body.group(0) and "_cpp_build_image()" in body.group(0)


@pytest.fixture(scope="module")
def otapi5() -> Dict[str, Path]:
    """The amd64 binaries of this tree's otapi5 sources: {target: path} and each -test variant."""
    if not sys.platform.startswith("linux"):
        _skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    bi = _cpp_build_image()
    out: Dict[str, Path] = {}
    for t in ("sdv-ota-pi5", "otapi5_vectors"):
        d = bi.CACHE / "amd64" / t / bi.sources_sha256(t)
        for name in (t, t + "-test"):
            if not (d / name).is_file():
                _skip_or_fail("no %s in %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`"
                              % (name, d))
            out[name] = d / name
    return out


def _vectors(otapi5: Dict[str, Path], cases: List[Dict[str, Any]], env: Optional[Dict[str, str]] = None,
             cwd: Optional[str] = None, timeout: float = 120) -> List[Dict[str, Any]]:
    r = subprocess.run([str(otapi5["otapi5_vectors"])], input="".join(json.dumps(c) + "\n" for c in cases),
                       capture_output=True, text=True, timeout=timeout, env=env, cwd=cwd)
    assert r.returncode == 0, r.stderr[-2000:]
    out = [json.loads(ln) for ln in r.stdout.splitlines()]
    assert len(out) == len(cases)
    return out


NOW_NS = 1767225600 * 10 ** 9                                 # 2026-01-01T00:00:00Z, a fixed design value


def _py_verify(rel: Any, data: bytes, sig: bytes, pub: Path, pin: str, now_ns: int) -> Tuple[bool, str]:
    import datetime
    now = datetime.datetime.fromtimestamp(now_ns // 1000 / 1e6, tz=datetime.timezone.utc)
    try:
        rel.verify(data, sig, str(pub), now, pin, allow_test=True)
    except rel.ReleaseRefused as exc:
        return False, str(exc)
    return True, ""


def _gate_cases(ph: Push) -> Dict[str, Dict[str, Any]]:
    st = ph.statement(test=False)
    [g] = st["companion_gates"]
    other = "sha256:" + "0" * 64
    none = {k: v for k, v in st.items() if k != "companion_gates"}
    return {"one": st, "two": dict(st, companions=[ph.digest, other], companion_gates=[dict(g, companion=other), g]),
            "none-needed": dict(none, companions=[]), "missing": none, "empty": dict(st, companion_gates=[]),
            "no-companion": dict(st, companions=[]), "one-of-two": dict(st, companions=[ph.digest, other]),
            "for-another": dict(st, companion_gates=[dict(g, companion=other)]),
            "twice": dict(st, companion_gates=[g, dict(g, run_id="run-2")]), "a-field-more": dict(st, companion_gates=[dict(g, extra="x")]),
            "a-field-less": dict(st, companion_gates=[{"companion": ph.digest, "record": "r"}]), "no-list": dict(st, companion_gates=g),
            "a-text": dict(st, companion_gates=["x"]), "record-form": dict(st, companion_gates=[dict(g, record="-r")]),
            "for-an-older-ota-lite": dict(st, compat=dict(st["compat"], ota_lite_min="1.2.9"))}


def _verify_cases(ph: Push) -> List[Tuple[str, bytes, bytes, Path, str, int]]:
    """(name, data, sig, pub, pin, now_ns): the release statement form under the test key, and each way it fails."""
    rel, pub, pin = ph.rel, ph.test_pub, ph.rel.key_pin(ph.test_pub)
    st = ph.statement()
    data = rel.canonical(st)
    sig = rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp))
    der = ph.keys / "test.pub.der"
    subprocess.run(["openssl", "pkey", "-pubin", "-in", str(pub), "-outform", "DER", "-out", str(der)], check=True,
                   capture_output=True, timeout=60)
    ec, ec_pub = ph.keys / "ec.pem", ph.keys / "ec.pub.pem"
    subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(ec)],
                   check=True, capture_output=True, timeout=60)
    subprocess.run(["openssl", "pkey", "-in", str(ec), "-pubout", "-out", str(ec_pub)], check=True, capture_output=True, timeout=60)
    garbage = ph.keys / "garbage.pem"
    garbage.write_bytes(b"-----BEGIN PUBLIC KEY-----\nnot a key\n-----END PUBLIC KEY-----\n")

    def signed(d: bytes, key: Optional[Path] = None) -> Tuple[bytes, bytes]:
        return d, rel.sign_bytes(d, key or ph.test_key, workdir=str(ph.tmp))
    flipped = bytes([sig[0] ^ 1]) + sig[1:]
    import test_sdv_ota_update as update                                 # here: it imports this module through ota-lite's tests

    new = dict(st, compat=dict(st["compat"], ota_lite_min="1.2.0"))
    t_after = 4102358400                                       # 2099-12-31T00:00:00Z, the fixture's not_after
    out = [
        ("valid", data, sig, pub, pin, NOW_NS),
        ("der-key", data, sig, der, pin, NOW_NS),
        ("flipped-sig", data, flipped, pub, pin, NOW_NS),
        ("short-sig", data, sig[:63], pub, pin, NOW_NS),
        ("tampered-byte", data.replace(b'"1.3.0"', b'"1.3.1"'), sig, pub, pin, NOW_NS),
        ("other-pin", data, sig, pub, "sha256:" + "0" * 64, NOW_NS),
        ("release-key", data, sig, ph.rel_pub, ph.rel.key_pin(ph.rel_pub), NOW_NS),
        ("wrong-key-kind", data, sig, ec_pub, "sha256:" + hashlib.sha256(b"x").hexdigest(), NOW_NS),
        ("unreadable-key", data, sig, garbage, pin, NOW_NS),
        ("absent-key", data, sig, ph.keys / "absent.pem", pin, NOW_NS),
        ("at-not-after", data, sig, pub, pin, t_after * 10 ** 9),
        ("a-microsecond-before-not-after", data, sig, pub, pin, t_after * 10 ** 9 - 1000),
        ("after-not-after", data, sig, pub, pin, (t_after + 1) * 10 ** 9),
        ("over-4096", *signed(rel.canonical(dict(st, app="a" * 4100))), pub, pin, NOW_NS),
        ("not-canonical", *signed(json.dumps(st, sort_keys=True, indent=1).encode("ascii")), pub, pin, NOW_NS),
        ("outside-the-format", *signed(rel.canonical(dict(st, extra=1))), pub, pin, NOW_NS),
        ("not-an-object", *signed(b"[1]"), pub, pin, NOW_NS),
        ("not-utf8", *signed(b'{"a":"\xff"}'), pub, pin, NOW_NS),
        ("duplicate-key", *signed(b'{"a":1,"a":2}'), pub, pin, NOW_NS),
        # the schema's limits, each side of the line (accepted or refused as release.verify does)
        ("scenarios-64", *signed(rel.canonical(dict(st, allowed_scenarios=["s%d" % i for i in range(64)]))), pub, pin, NOW_NS),
        ("scenarios-65", *signed(rel.canonical(dict(st, allowed_scenarios=["s%d" % i for i in range(65)]))), pub, pin, NOW_NS),
        ("companions-8", *signed(rel.canonical(dict(st, companions=["sha256:%064x" % (i + 1) for i in range(8)]))), pub, pin, NOW_NS),
        ("companions-9", *signed(rel.canonical(dict(st, companions=["sha256:%064x" % (i + 1) for i in range(9)]))), pub, pin, NOW_NS),
        ("test-with-a-cloud-gate", *signed(rel.canonical(dict(st, cloud_gate={"record": "20991231-ota-s1", "run_id": "run-1"}))),
         pub, pin, NOW_NS),
        # more of the form's rules, and a leap day of a year that 400 divides (a real date)
        ("a-companion-twice", *signed(rel.canonical(dict(st, companions=[ph.digest, ph.digest]))), pub, pin, NOW_NS),
        ("sequence-0", *signed(rel.canonical(dict(st, sequence=0))), pub, pin, NOW_NS),
        ("sequence-2-53", *signed(rel.canonical(dict(st, sequence=2 ** 53))), pub, pin, NOW_NS),
        ("ota-lite-min-of-two-parts", *signed(rel.canonical(dict(st, compat=dict(st["compat"], ota_lite_min="1.1")))), pub, pin,
         NOW_NS),
        ("host-role-pc", *signed(rel.canonical(dict(st, host_role="pc"))), pub, pin, NOW_NS),
        ("leap-day-2400", *signed(rel.canonical(dict(st, not_after="2400-02-29T00:00:00Z"))), pub, pin, NOW_NS),
        # the form's other rules, one broken at a time under the test key (only a push by hand can meet them)
        ("arch-amd64", *signed(rel.canonical(dict(st, arch="amd64"))), pub, pin, NOW_NS),
        ("manifest-digest-x", *signed(rel.canonical(dict(st, manifest_digest="x"))), pub, pin, NOW_NS),
        ("l4t-r39", *signed(rel.canonical(dict(st, compat=dict(st["compat"], l4t="R39")))), pub, pin, NOW_NS),
        ("statement-id-2", *signed(rel.canonical(dict(st, statement="sdv-ota-release/2"))), pub, pin, NOW_NS),
        ("companion-x", *signed(rel.canonical(dict(st, companions=["x"]))), pub, pin, NOW_NS),
        ("image-id-x", *signed(rel.canonical(dict(st, image_id="x"))), pub, pin, NOW_NS),
        ("vss-digest-x", *signed(rel.canonical(dict(st, compat=dict(st["compat"], vss_generation_digest="x")))), pub, pin, NOW_NS),
        ("compat-extra-key", *signed(rel.canonical(dict(st, compat=dict(st["compat"], extra="1")))), pub, pin, NOW_NS),
        ("app-upper-case", *signed(rel.canonical(dict(st, app="App"))), pub, pin, NOW_NS),
        ("version-of-two-parts", *signed(rel.canonical(dict(st, version="1.3"))), pub, pin, NOW_NS),
        ("scenarios-none", *signed(rel.canonical(dict(st, allowed_scenarios=[]))), pub, pin, NOW_NS),
        ("scenario-with-a-space", *signed(rel.canonical(dict(st, allowed_scenarios=["s 1"]))), pub, pin, NOW_NS),
        # the fields ota-lite 1.2.0 reads (test_sdv_ota_update.py's cases, each through both readers)
        *[("new-" + k, *signed(rel.canonical(dict(new, **v))), pub, pin, NOW_NS) for k, v in update.BAD.items() if "guest" not in k],
        ("information", *signed(rel.canonical(dict(new, information=update.INFO))), pub, pin, NOW_NS),
        ("information-manual", *signed(rel.canonical(dict(new, information=dict(update.INFO, manual="Chapter 4", unavailable=[])))),
         pub, pin, NOW_NS),
        ("information-function", *signed(rel.canonical(dict(new, information=dict(update.INFO, function="f" * 40)))), pub, pin, NOW_NS),
        ("rxswin", *signed(rel.canonical(dict(new, rxswin=[{"regulation": "R79", "code": ""}, {"regulation": "R48", "code": "A-1/2 b"}]))),
         pub, pin, NOW_NS),
        ("rxswin-R079", *signed(rel.canonical(dict(new, rxswin=[{"regulation": "R079", "code": ""}]))), pub, pin, NOW_NS),
        # the companions' gates (test_sdv_ota_release.py): what a release has to name, and a test statement may not
        *[("gates-" + k, *signed(rel.canonical(v), key=ph.rel_key), ph.rel_pub, rel.key_pin(ph.rel_pub), NOW_NS) for k, v in _gate_cases(ph).items()],
        ("gates-in-a-test", *signed(rel.canonical(dict(new, companion_gates=ph.statement(test=False)["companion_gates"],
                                                       compat=dict(new["compat"], ota_lite_min="1.3.0")))), pub, pin, NOW_NS),
        ("second-60", *signed(rel.canonical(dict(st, not_after="2099-12-31T00:00:60Z"))), pub, pin, NOW_NS),
    ]
    return out


# the strict reader refuses these at the first parse ("not JSON"); the Python refuses each later
# (canonical, the format). A documented exception: compared by the outcome (refused), not by the text.
STRICT_READER = [
    ("nan", b'{"a":NaN}'), ("infinity", b'{"a":Infinity}'), ("minus-infinity", b'{"a":-Infinity}'),
    ("int-outside-int64", b'{"a":' + str(2 ** 70).encode() + b"}"), ("lone-surrogate", b'{"a":"\\ud800"}'),
    ("nesting-over-64", b'{"a":' + b"[" * 70 + b"]" * 70 + b"}"),
]


def test_cppc_the_c_plus_plus_verify_agrees_with_release_verify(ph, otapi5):
    cases = _verify_cases(ph)
    got = _vectors(otapi5, [{"op": "verify", "data": d.hex(), "sig": s.hex(), "pub": str(p), "pin": pin.split(":", 1)[1],
                             "now_ns": n} for _w, d, s, p, pin, n in cases])
    for (what, d, s, p, pin, n), g in zip(cases, got):
        ok, text = _py_verify(ph.rel, d, s, p, pin, n)
        assert g["ok"] == ok, (what, g, text)
        if text.startswith("the statement is outside the format"):
            assert g["refused"] == "the statement is outside the format", what     # the fixed text
        else:
            assert g["refused"] == text, (what, g["refused"], text)
        if ok:
            assert g["image_id"] == ph.statement()["image_id"] and g["companions"] == json.loads(d)["companions"]
    assert [g["ok"] for g in got[:2]] == [True, True]
    by_name = {c[0]: g["ok"] for c, g in zip(cases, got)}
    assert {k for k, ok in by_name.items() if ok and ("new-" in k or "information" in k or "rxswin" in k)} == {
        "information", "information-manual", "information-function", "rxswin"}
    assert [by_name[k] for k in ("scenarios-64", "scenarios-65", "companions-8", "companions-9", "test-with-a-cloud-gate")] == [
        True, False, True, False, False]
    assert {k for k, ok in by_name.items() if k.startswith("gates-") and ok} == {"gates-one", "gates-two", "gates-none-needed"}
    assert [by_name[k] for k in ("a-companion-twice", "sequence-0", "sequence-2-53", "ota-lite-min-of-two-parts", "host-role-pc",
                                 "leap-day-2400")] == [False] * 5 + [True]
    assert [by_name[k] for k in ("arch-amd64", "manifest-digest-x", "l4t-r39", "statement-id-2", "companion-x")] == [False] * 5


def test_cppc_a_key_file_that_is_a_fifo_is_refused_by_both_and_waited_on_by_neither(ph, otapi5, monkeypatch):
    """A FIFO nobody writes: the Python's openssl is ended at its bound (shortened here), the C++ opens it without blocking and
    answers at once. Both refuse; the texts differ (one names the bound)."""
    fifo = ph.keys / "fifo.pem"
    os.mkfifo(str(fifo))
    data, pin = ph.rel.canonical(ph.statement()), ph.rel.key_pin(ph.test_pub)
    sig = ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp))
    [g] = _vectors(otapi5, [{"op": "verify", "data": data.hex(), "sig": sig.hex(), "pub": str(fifo), "pin": pin.split(":", 1)[1],
                             "now_ns": NOW_NS}], timeout=20)
    monkeypatch.setattr(ph.rel, "OPENSSL_TIMEOUT_S", 1)
    ok, _text = _py_verify(ph.rel, data, sig, fifo, pin, NOW_NS)
    assert not ok and not g["ok"] and g["refused"] == "openssl cannot read the key"


@pytest.mark.parametrize("what,data", STRICT_READER, ids=[w for w, _d in STRICT_READER])
def test_cppc_the_strict_readers_classes_are_refused_by_both(ph, otapi5, what, data):
    sig = ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp))
    pin = ph.rel.key_pin(ph.test_pub)
    [g] = _vectors(otapi5, [{"op": "verify", "data": data.hex(), "sig": sig.hex(), "pub": str(ph.test_pub),
                             "pin": pin.split(":", 1)[1], "now_ns": NOW_NS}])
    ok, text = _py_verify(ph.rel, data, sig, ph.test_pub, pin, NOW_NS)
    assert not ok and not g["ok"]
    assert g["refused"] == "the statement is not JSON", g


def test_cppc_a_bad_openssl_config_changes_nothing(ph, otapi5, tmp_path):
    """the binary loads no OpenSSL config (OPENSSL_INIT_NO_LOAD_CONFIG): OPENSSL_CONF naming a config that
    does not parse gives the same replies as without it."""
    bad = tmp_path / "bad.cnf"
    bad.write_bytes(b"[ openssl_init\nthis is = not = a config\n.include /nonexistent/x\n")
    fips = tmp_path / "fips-only.cnf"                          # parses, and would leave no Ed25519 if it were loaded
    fips.write_bytes(b"openssl_conf = openssl_init\n[openssl_init]\nalg_section = evp_properties\n"
                     b"[evp_properties]\ndefault_properties = fips=yes\n")
    cases = [{"op": "verify", "data": d.hex(), "sig": s.hex(), "pub": str(p), "pin": pin.split(":", 1)[1], "now_ns": n}
             for _w, d, s, p, pin, n in _verify_cases(ph)]
    env = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C"}
    plain = _vectors(otapi5, cases, env=env)
    assert plain[0]["ok"]
    for conf in (bad, fips):
        assert _vectors(otapi5, cases, env=dict(env, OPENSSL_CONF=str(conf))) == plain, conf.name


def test_cppc_the_c_plus_plus_payload_check_agrees_with_pi5_payload(ph, pl, otapi5, tmp_path):
    good = ph.payload
    cases: List[Tuple[str, Path]] = [("good", good), ("absent", tmp_path / "absent")]

    def variant(name: str, edit: Any) -> None:
        d = tmp_path / name
        shutil.copytree(str(good), str(d))
        edit(d)
        cases.append((name, d))
    variant("extra-file", lambda d: (d / "extra").write_bytes(b"x"))
    variant("cr-in-list", lambda d: (d / "payload.lst").write_bytes((d / "payload.lst").read_bytes().replace(b"\n", b"\r\n", 1)))
    variant("first-line", lambda d: (d / "payload.lst").write_bytes(b"x" + (d / "payload.lst").read_bytes()))
    variant("body-changed", lambda d: (d / "car_units_persist.sh").write_bytes(b"#!/bin/sh\n"))
    variant("no-list", lambda d: (d / "payload.lst").unlink())
    link = tmp_path / "link"
    link.symlink_to(good)
    cases.append(("a-link", link))
    for n, size in (("file-1-mib", 1 << 20), ("file-1-mib-plus-1", (1 << 20) + 1)):      # the line of a listed file
        cases.append((n, _payload_dir(tmp_path / n, [("big.bin", b"x" * size)], "big.bin")))
    got = _vectors(otapi5, [{"op": "payload", "dir": str(d)} for _w, d in cases])
    for (what, d), g in zip(cases, got):
        try:
            digest, parts, bodies = pl.load(d)
        except pl.PayloadRefused as exc:
            assert g == {"ok": False, "refused": str(exc)}, (what, g)
            continue
        assert g["ok"] and g["digest"] == digest, (what, g)
        assert g["vhal"] == parts["vhal"] and g["files"] == [list(f) for f in parts["files"]] and g["run"] == parts["run"]
        assert g["bodies"] == {k: hashlib.sha256(v).hexdigest() for k, v in bodies.items()}


def test_cppc_the_payload_and_hand_over_bounds_are_the_references_and_the_plans(pl):
    """each size constant of the binary's header, against pi5_payload's or the hand-over's value (a header line is 128
    bytes with its LF, the statement 64 KiB)."""
    text = (CPP_DIR / "otapi5" / "otapi5.hpp").read_text(encoding="utf-8")

    def const(name: str) -> int:
        [(a, b)] = re.findall(r"^constexpr std::size_t %s = (\d+)u?(?: << (\d+))?;" % name, text, re.M)
        return int(a) << int(b or 0)
    assert const("PAYLOAD_MAX_ROWS") == pl.MAX_ROWS
    assert [const(n) for n in ("PAYLOAD_MAX_FILES", "PAYLOAD_MAX_FILE_BYTES", "PAYLOAD_MAX_LIST_BYTES", "HANDOVER_S_MAX",
                               "HANDOVER_HEAD_MAX")] == [pl.MAX_FILES, pl.MAX_FILE_BYTES, pl.MAX_LIST_BYTES, 64 << 10, 128]


def test_cppc_the_c_plus_plus_list_parse_agrees_with_parse_list(pl, otapi5, tmp_path):
    """Every list test_a_list_outside_the_format_is_refused holds, the good one and the bounds: the same answer and text."""
    lists = [(p.id, p.values[0]) for p in _bad_lists()] + [("good", _with(_good()))]
    g = _good()
    sixteen = ["file %s f%02d" % (_sha(b""), i) for i in range(17)]
    lists += [("17-files", _with(g[:2] + sixteen + ["run f00"])), ("16-files", _with(g[:2] + sixteen[:16] + ["run f00"])),
              ("over-64-KiB", _with(g[:2] + ["vhal 0x%08x" % (0x11000000 + i) for i in range(4200)] + g[4:])), ("empty", b"")]
    lists += [("%d-rows" % n, _with(g[:2] + ["vhal 0x%08x" % (0x11000000 + i) for i in range(n)] + g[4:])) for n in (32, 33)]
    cases = []
    for i, (_what, lst) in enumerate(lists):
        d = _payload_dir(tmp_path / ("p%02d" % i), FILES, "a.sh", lst=lst)
        cases.append({"op": "payload", "dir": str(d)})
    for (what, _lst_bytes), case, got in zip(lists, cases, _vectors(otapi5, cases)):
        try:
            digest = pl.load(case["dir"])[0]
        except pl.PayloadRefused as exc:
            assert got == {"ok": False, "refused": str(exc)}, (what, got)
        else:
            assert got["ok"] and got["digest"] == digest, what
    got = {what: r for (what, _lst_bytes), r in zip(lists, _vectors(otapi5, cases))}
    assert got["32-rows"]["ok"] and got["33-rows"] == {"ok": False, "refused": "the list names more than 32 vhal rows"}
    assert [r["ok"] for r in got.values()].count(True) == 2


def _handover(s: bytes, g: bytes, **over: Any) -> bytes:
    head = over.get("head", b"sdv-ota-pi5-handover/1 %d %d %s\n" % (over.get("ls", len(s)), over.get("lg", len(g)),
                                                                    over.get("dig", hashlib.sha256(s).hexdigest().encode())))
    return head + s + g + over.get("tail", b"")


HANDOVER = [
    ("good", _handover(b'{"a":1}', b"g" * 64), True),
    ("statement-length-short", _handover(b'{"a":1}', b"g" * 64, ls=6), False),
    ("statement-length-long", _handover(b'{"a":1}', b"g" * 64, ls=8), False),
    # one byte short, the header's length and digest naming the statement and the signature's first byte
    ("short-by-one-digest-right", _handover(b'{"a":1}g', b"g" * 63, lg=64), False),
    ("trailing-byte", _handover(b'{"a":1}', b"g" * 64, tail=b"x"), False),
    ("digest-other", _handover(b'{"a":1}', b"g" * 64, dig=b"0" * 64), False),
    ("digest-upper", _handover(b'{"a":1}', b"g" * 64, dig=hashlib.sha256(b'{"a":1}').hexdigest().upper().encode()), False),
    ("signature-63", _handover(b'{"a":1}', b"g" * 63), False),
    ("statement-over-64k", _handover(b"s" * 65537, b"g" * 64), False),
    ("statement-64k", _handover(b"s" * 65536, b"g" * 64), True),
    ("empty-statement", _handover(b"", b"g" * 64), True),          # a well-formed frame: the statement check refuses it
    ("another-format", _handover(b"s", b"g" * 64, head=b"sdv-ota-pi5-handover/2 1 64 " +
                                 hashlib.sha256(b"s").hexdigest().encode() + b"\n"), False),
    ("no-newline", b"sdv-ota-pi5-handover/1 1 64", False),
    ("leading-zero", _handover(b"s", b"g" * 64, head=b"sdv-ota-pi5-handover/1 01 64 " +
                               hashlib.sha256(b"s").hexdigest().encode() + b"\n"), False),
    ("empty", b"", False),
]


@pytest.mark.parametrize("what,frame,ok", HANDOVER, ids=[w for w, _f, _o in HANDOVER])
def test_cppc_the_handover_frame_is_read_exactly(otapi5, what, frame, ok):
    """The frame: header, S (at most 64 KiB, its sha256 in the header), G (64 bytes), then EOF; anything else refused."""
    [g] = _vectors(otapi5, [{"op": "handover", "frame": frame.hex()}])
    assert g["ok"] is ok, (what, g)
    if ok:
        head, rest = frame.split(b"\n", 1)
        assert bytes.fromhex(g["statement"]) == rest[:-64] and bytes.fromhex(g["signature"]) == rest[-64:]


def test_cppc_resolve_and_inside_agree_with_realpath_and_ota_manifest_inside(otapi5, tmp_path):
    """resolve() follows each component as realpath does (a link then '..' is the link's target's parent);
    inside is ota_manifest.inside(path, root) with --repo's root; a loop of links has no real path and counts as inside."""
    om = _import("ota_manifest")
    repo, other = tmp_path / "repo", tmp_path / "other-tree"
    (repo / "sdv" / "ota").mkdir(parents=True)
    (other / "sdv").mkdir(parents=True)
    (repo / "out-link").symlink_to(other / "sdv")
    (repo / "in-link").symlink_to(repo / "sdv" / "ota")
    (tmp_path / "loop-a").symlink_to(tmp_path / "loop-b")
    (tmp_path / "loop-b").symlink_to(tmp_path / "loop-a")
    paths = [str(repo / "sdv" / "ota" / "x"), str(repo / "out-link" / "x"), str(repo / "out-link" / ".." / "sdv"),
             str(repo / "in-link" / ".." / "x"), str(other / "sdv" / "x"), str(repo), str(repo) + "-sibling",
             str(repo / "sdv" / ".." / ".." / "repo" / "x"), str(tmp_path / "loop-a" / "x"), "relative/x", "/",
             str(repo / "no" / "such" / ".." / "x"), str(tmp_path / "loop-b")]
    got = _vectors(otapi5, [{"op": "resolve", "path": p} for p in paths] +
                   [{"op": "inside", "path": p, "repo": str(repo)} for p in paths], cwd=str(repo))
    saved = os.getcwd()
    os.chdir(str(repo))
    try:
        want = [os.path.realpath(p) for p in paths] + [om.inside(p, repo) for p in paths]
    finally:
        os.chdir(saved)
    assert [g.get("path", g.get("inside")) for g in got] == want
    assert [w for p, w in zip(paths, want[len(paths):]) if "loop" in p] == [True, True]


def test_cppc_a_der_key_with_a_trailing_byte_is_read_as_openssl_pkey_reads_it(ph, otapi5):
    """openssl pkey -pubin (the Python's reader) takes a DER key with bytes after it; the C++ answers the same."""
    der = ph.keys / "trailing.der"
    subprocess.run(["openssl", "pkey", "-pubin", "-in", str(ph.test_pub), "-outform", "DER", "-out", str(der)], check=True,
                   capture_output=True, timeout=60)
    der.write_bytes(der.read_bytes() + b"\0")
    data = ph.rel.canonical(ph.statement())
    sig = ph.rel.sign_bytes(data, ph.test_key, workdir=str(ph.tmp))
    pin = ph.rel.key_pin(ph.test_pub)
    [g] = _vectors(otapi5, [{"op": "verify", "data": data.hex(), "sig": sig.hex(), "pub": str(der),
                             "pin": pin.split(":", 1)[1], "now_ns": NOW_NS}])
    ok, text = _py_verify(ph.rel, data, sig, der, pin, NOW_NS)
    assert (g["ok"], g["refused"]) == (ok, text)


# --- the whole push in lockstep -----------------------------------------------------------------------------------------
# Every push test above runs twice with the same stand-ins and the same keys: once over ota_pi5.main, once over the
# sdv-ota-pi5-test binary, whose clock is the test's fake clock (SDVCPP_CLOCK_FD) and whose adb, docker and ip are
# executables that hand each call to the test's fake. Both runs must pass the test, and then every call (argv, stdin),
# the exit codes, stdout, stderr, the state directory's files byte for byte, the sleeps and the device's end state must
# be equal. Not compared: each call's time bound (the stand-in cannot see it), and what the README lists as different.

WALL0 = 1767225600.25                                          # 2026-01-01, a fixed design value: the push's wall clock

SHIM = r'''#!%s -IS
import _socket, marshal, os, sys
s = _socket.socket(_socket.AF_UNIX, _socket.SOCK_STREAM)
s.connect(%r)
d = marshal.dumps((%r, sys.argv[1:], sys.stdin.buffer.read()))
s.sendall(len(d).to_bytes(4, "big") + d)
got = b""
while True:
    c = s.recv(65536)
    if not c:
        break
    got += c
rc, out, err = marshal.loads(got)
sys.stdout.buffer.write(out)
sys.stdout.buffer.flush()
sys.stderr.buffer.write(err)
sys.stderr.buffer.flush()
os._exit(rc)
'''

PUSH_BROKER = r'''
import json, sys, time
from concurrent import futures
sys.dont_write_bytecode = True
import grpc
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
CUR = [None, None, None, None]
N = [0]


class Fake(val_pb2_grpc.VALServicer):
    def GetValue(self, request, context):
        kind, value, stamp, others = CUR
        leaf = request.signal_id.path
        if leaf == "Vehicle.Speed":
            N[0] += 1
        elif leaf not in (others or {}):
            context.abort(grpc.StatusCode.NOT_FOUND, "made-up: not in the catalogue")
        if stamp == "live":                             # a provider that writes all the time, on the real clock
            stamp = time.time_ns()
        if others is not None:                          # a car read once a second: a list a leaf, an item a second
            values = others[leaf]
            kind, value, *older_ns = values[min(N[0], len(values)) - 1]
            stamp += (N[0] - 1) * 10 ** 9 - sum(older_ns)
            if leaf.endswith(".Source"):                # as the pinned one: each write has its own time, and this one is made first
                stamp -= 1000
        if kind == "abort":
            context.abort(grpc.StatusCode.UNKNOWN, "made-up: the read fails")
        dp = types_pb2.Datapoint()
        if kind is not None:
            dp.value.CopyFrom(types_pb2.Value(**{kind: value}))
        if stamp is not None:
            dp.timestamp.FromNanoseconds(stamp)
        return val_pb2.GetValueResponse(data_point=dp)


server = grpc.server(futures.ThreadPoolExecutor(max_workers=2))
val_pb2_grpc.add_VALServicer_to_server(Fake(), server)
print(server.add_insecure_port("127.0.0.1:0"), flush=True)
server.start()
for line in sys.stdin:
    CUR[:], N[0] = json.loads(line), 0
    print("ok", flush=True)
server.stop(0)
'''

NO_BROKER = "127.0.0.1:1"


def _grpc_python() -> str:
    """A Python with kuksa-client 0.6.0, as test_sdv_cpp_base.py finds it."""
    given = os.environ.get("SDVCPP_GRPC_PYTHON")
    cands = [given] if given else [sys.executable, str(Path.home() / "sdv-cache" / "probe-venv" / "bin" / "python")]
    for py in cands:
        if os.path.exists(py) and subprocess.run(
                [py, "-I", "-c", "import grpc, kuksa.val.v2.val_pb2_grpc; from importlib.metadata import version; "
                                 "assert version('kuksa-client') == '0.6.0'"], capture_output=True, timeout=120).returncode == 0:
            return py
    _skip_or_fail("needs a Python with grpcio and kuksa-client 0.6.0 (SDVCPP_GRPC_PYTHON, or WSL's probe venv)")
    return ""


class Broker:
    """A fake databroker in a process of its own, answering Vehicle.Speed with the value and the stamp set before each push."""

    def __init__(self, where: Path) -> None:
        script = where / "push_broker.py"
        script.write_text(PUSH_BROKER, encoding="utf-8")
        self.p = subprocess.Popen([_grpc_python(), "-I", "-B", str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        assert self.p.stdout is not None
        self.target = "127.0.0.1:%d" % int(self.p.stdout.readline())

    def set(self, factory: Callable[[], Any], wall: Optional[float]) -> str:
        """The address to read from so that the leaf answers as `factory()`'s source does, stamped the source's age_ns before
        `wall` (no age: no stamp; no wall: stamped as it is read); no source: nothing listens."""
        try:
            source = factory()
        except Exception:  # noqa: BLE001 -- whatever the stand-in raises: there is no source
            return NO_BROKER
        try:
            v = source.read(["Vehicle.Speed"])["Vehicle.Speed"]
        except Exception:  # noqa: BLE001 -- whatever the stand-in raises: the read fails
            cur: List[Any] = ["abort", None]
        else:
            cur = [None, None] if v is None else ["bool", v] if isinstance(v, bool) else \
                list(v) if isinstance(v, tuple) else ["float", v]     # a tuple names the value's kind itself
        age_ns = getattr(source, "age_ns", 0)
        cur += ["live" if wall is None else None if age_ns is None else round(wall * 1e9) - age_ns, getattr(source, "seconds", None)]
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.write(json.dumps(cur).encode("ascii") + b"\n")
        self.p.stdin.flush()
        assert self.p.stdout.readline() == b"ok\n"
        return self.target

    def close(self) -> None:
        assert self.p.stdin is not None
        self.p.stdin.close()
        self.p.wait(timeout=30)


@pytest.fixture(scope="module")
def push_broker(otapi5, tmp_path_factory) -> Iterator[Broker]:
    b = Broker(tmp_path_factory.mktemp("push-broker"))
    yield b
    b.close()


def _abstract() -> str:
    return "\0sdv-otapi5-%d-%s" % (os.getpid(), os.urandom(8).hex())


class Tools:
    """adb, docker and ip as executables under `where`; each call goes to `run` (a Fake) in the test's process, under the
    stand-in's own name. An error the stand-in raises is kept in `errors` (the tool then exits 125)."""

    NAMES = {"orin-adb": ADB, "docker": DOCKER, "ip": IP}

    def __init__(self, where: Path, run: Any) -> None:
        self.run, self.where = run, where
        self.errors: List[BaseException] = []
        where.mkdir(parents=True, exist_ok=True)
        path = _abstract()
        for name in self.NAMES:
            (where / name).write_text(SHIM % (sys.executable, path, name), encoding="utf-8")
            os.chmod(str(where / name), 0o755)
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(8)
        threading.Thread(target=self._serve, daemon=True).start()

    def path(self, constant: str) -> str:
        return str(self.where / {v: k for k, v in self.NAMES.items()}[constant])

    def _serve(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            with c, c.makefile("rb") as f:
                name, words, data = marshal.loads(f.read(int.from_bytes(f.read(4), "big")))
                argv = [self.NAMES[name]] + words
                given = data if data or words[2:4] == ["shell", "-T"] else None
                try:
                    rc, out, err = self.run(argv, 1.0, given)
                except BaseException as exc:  # noqa: BLE001 -- the test's own thread raises it again
                    self.errors.append(exc)
                    rc, out, err = 125, "", ""
                with contextlib.suppress(OSError):              # a push killed meanwhile reads no answer
                    c.sendall(marshal.dumps((rc, out.encode("utf-8"), err.encode("utf-8"))))
                    c.shutdown(socket.SHUT_WR)

    def close(self) -> None:
        self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


def _wall(clock: Callable[[], float]) -> float:
    return WALL0 + clock() - 1000.0


def answer_clock(sock: socket.socket, clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """The -test binary's clock (sdvcpp's clock_virtual): `now` and `sleep NS`, from the test's fake clock."""
    with sock, sock.makefile("rwb", buffering=0) as f:
        for line in f:
            if line == b"now\n":
                f.write(b"%d %d\n" % (round(clock() * 1e9), round(_wall(clock) * 1e9)))
            else:
                sleep(int(line.split()[1]) / 1e9)
                f.write(b"ok\n")


class World:
    """ota_pi5 as the push tests see it, with each main() recorded: its exit, its output and every call it makes."""

    def __init__(self, pi5: Any) -> None:
        self._pi5 = pi5
        self.trace: List[Any] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._pi5, name)

    def main(self, argv: Sequence[str], run: Any = None, source_factory: Any = None, clock: Any = None,
             sleep: Any = None) -> int:
        calls: List[Any] = []

        def recorded(cmd: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
            calls.append((list(cmd), data))
            return run(cmd, timeout, data)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = self.push(list(argv), recorded, source_factory, clock, sleep)
        self.trace.append({"rc": rc, "out": out.getvalue(), "err": err.getvalue(), "calls": calls})
        sys.stdout.write(out.getvalue())
        sys.stderr.write(err.getvalue())
        return rc

    def push(self, argv: List[str], run: Any, source_factory: Any, clock: Any, sleep: Any) -> int:
        return self._pi5.main(argv, run=run, source_factory=source_factory, wall=lambda: _wall(clock), clock=clock, sleep=sleep)


class CppWorld(World):
    """The same, main() run by the sdv-ota-pi5-test binary."""

    def __init__(self, pi5: Any, binary: Path, broker: Broker, tmp: Path) -> None:
        super().__init__(pi5)
        self.binary, self.broker, self.tmp, self.n = binary, broker, tmp, 0

    def options(self, argv: List[str], tools: Tools) -> List[str]:
        """ota_pi5's options as the binary's; what the binary does not know is left as it is."""
        out: List[str] = []
        i = 0
        while i < len(argv):
            k, v = argv[i], argv[i + 1] if i + 1 < len(argv) else None
            if not k.startswith("--") or v is None:
                out.append(k)
                i += 1
                continue
            i += 2
            if k == "--manifest":
                pinned = json.loads(Path(v).read_text(encoding="utf-8"))["ota"]
                for kind in ("test", "release"):
                    if kind + "_key" in pinned:
                        key = pinned[kind + "_key"]
                        out += ["--%s-key" % kind, key["pub"], "--%s-key-pin" % kind, key["pin"].split(":", 1)[1]]
            elif k in ("--armed-marker", "--measurement-marker"):
                out += [k[:-len("-marker")], v]
            elif k in ("--adb", "--ip"):
                out += [k, tools.path(v)]
            elif k == "--docker":
                words = shlex.split(v)
                out += [k, tools.path(words[0])] + [w for word in words[1:] for w in ("--docker-word", word)]
            elif k not in ("--host-role", "--arch"):
                out += [k, v]
        return out

    def push(self, argv: List[str], run: Any, source_factory: Any, clock: Any, sleep: Any) -> int:
        self.n += 1
        tools = Tools(self.tmp / ("tools-%d" % self.n), run)
        try:
            args = self.options(argv[1:], tools)
            args = ["--repo", str(ROOT), "--kuksa", self.broker.set(source_factory, _wall(clock))] + self.image() + args
            return self.spawn([argv[0]] + args, tools, clock, sleep)
        finally:
            tools.close()

    def image(self) -> List[str]:
        ai = self._pi5.vhal_orin().ai
        try:
            return ["--adb-image", ai.image_pin()["id"]]
        except ai.PinError:
            return []

    def spawn(self, args: List[str], tools: Tools, clock: Any, sleep: Any, frame: bytes = b"") -> int:
        a, b = socket.socketpair()
        t = threading.Thread(target=answer_clock, args=(a, clock, sleep), daemon=True)
        t.start()
        with b:
            r = subprocess.run([str(self.binary)] + args, input=frame, capture_output=True, timeout=300, pass_fds=(b.fileno(),),
                               env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C", "SDVCPP_CLOCK_FD": str(b.fileno())})
        t.join(30)
        if tools.errors:
            raise tools.errors[0]
        for to, text in ((sys.stdout, r.stdout), (sys.stderr, r.stderr)):
            to.write("".join(ln.replace("sdv-ota-pi5:", "ota_pi5:", 1) if ln.startswith("sdv-ota-pi5:") else ln
                             for ln in text.decode("utf-8").splitlines(keepends=True)))
        return r.returncode

    def verified(self, ph: Push, frame: bytes, drop: str = "", over: Optional[Dict[str, str]] = None,
                 flags: Sequence[str] = ()) -> int:
        """push-verified, as ota-lite's hook spawns it, with `frame` on its stdin (`drop`: an option left out; `over`: options
        given another value; `flags`: options with none)."""
        self.n += 1
        tools = Tools(self.tmp / ("tools-%d" % self.n), ph.fake)
        a = {"--payload": str(ph.payload), "--state": str(ph.state), "--serial-file": str(_serial_file(ph)), "--adb": tools.path(ADB),
             "--docker": tools.path(DOCKER), "--ip": tools.path(IP), "--sys-net": str(ph.sys_net), "--proc": str(ph.proc),
             "--test-key": str(ph.test_pub), "--test-key-pin": ph.rel.key_pin(ph.test_pub).split(":", 1)[1],
             "--armed": str(ph.armed), "--measurement": str(ph.measurement), "--kuksa": self.broker.set(lambda: ph.source, _wall(ph.clock)),
             "--home": str(ph.tmp), "--repo": str(ROOT), "--adb-image": ADB_IMAGE_ID}
        a.update(over or {})
        a.pop(drop, None)
        try:
            return self.spawn(["push-verified"] + [w for kv in a.items() for w in kv] + list(flags), tools, ph.clock, ph.clock.sleep, frame)
        finally:
            tools.close()


LOCKSTEP_NOT = {                                               # push tests with no counterpart in the binary, each with why
    "test_the_serial_is_read_before_the_statement_is_checked": "the binary reads no manifest; the order is held by "
                                                               "test_a_bad_serial_file_comes_before_a_statement_that_does_not_verify",
    "test_any_error_after_activate_ends_in_a_rollback_with_its_kind_logged": "raises a Python error inside the process; the "
                                                                             "log's error after activate is in lockstep",
    "test_an_error_before_activate_that_is_no_oserror_is_raised_and_nothing_is_activated": "raises a Python error inside it",
    "test_an_oserror_before_activate_is_a_refusal_with_its_kind_logged_and_no_adb_call": "replaces a Python method",
    "test_s4_a_launch_refusal_is_a_stop_at_device_with_the_serial_and_address_taken_out": "replaces a Python function",
    "test_the_push_calls_ota_lites_gate_function": "spies on a Python function",
}
# the cases compared by exit, step and status only, not by the reason's text
BY_STEP_ONLY = ("test_a_statement_outside_the_format_ends_the_push_at_statement",
                "test_a_release_whose_companion_has_no_gate_is_refused",
                "test_a_signed_statement_a_byte_off_its_json_ends_the_push_at_statement")


def _lockstep_cases() -> List[Any]:
    """(test, its parameters) for every push test above, each parametrize mark expanded."""
    out = []
    for name, f in list(globals().items()):
        if not name.startswith("test_") or name.startswith("test_cppc_") or name in LOCKSTEP_NOT or not callable(f) \
                or "ph" not in inspect.signature(f).parameters:
            continue
        rows: List[Tuple[str, Dict[str, Any]]] = [(name[len("test_"):], {})]
        for m in getattr(f, "pytestmark", []):
            if m.name != "parametrize":
                continue
            names = [n.strip() for n in m.args[0].split(",")]
            values = [(v,) if len(names) == 1 else tuple(v) for v in m.args[1]]
            ids = m.kwargs.get("ids") or [v[0] if isinstance(v[0], str) else str(i) for i, v in enumerate(values)]
            rows = [(rid + "-" + i, dict(have, **dict(zip(names, v)))) for rid, have in rows for i, v in zip(ids, values)]
        out += [pytest.param(name, kw, id=rid) for rid, kw in rows]
    return out


def _state_files(ph: Push, by_step: bool) -> Dict[str, Any]:
    """The state directory: each entry's kind, mode and bytes; the log's lines with only the documented differences masked
    (the name of a speed that could not be read; the reason where `by_step`)."""
    out: Dict[str, Any] = {}
    for p in sorted(ph.state.rglob("*")):
        st = p.lstat()
        body: Any = os.readlink(str(p)).replace(str(ph.tmp), "<tmp>") if stat.S_ISLNK(st.st_mode) else \
            p.read_bytes() if stat.S_ISREG(st.st_mode) else None
        if p.name == "ota-pi5.jsonl" and isinstance(body, bytes):
            lines: List[Any] = []
            for ln in body.splitlines(keepends=True):
                e = json.loads(ln)
                if e["event"] in ("speed-error", "source-error"):
                    ln = b"<the speed was not read>"
                elif by_step and "reason" in e:
                    ln = json.dumps(dict(e, reason="<not compared>"), sort_keys=True).encode("ascii")
                lines.append(ln)
            body = lines
        out[p.name] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), body)
    return out


@pytest.mark.parametrize("name,params", _lockstep_cases())
def test_cppc_the_push_in_lockstep(name, params, otapi5, push_broker, pi5, rel, pl, tmp_path, capsys):
    if MISSING:
        pytest.skip("openssl Ed25519: " + MISSING)
    f = globals()[name]
    traces: List[Any] = []
    for which in ("python", "c++"):
        tmp = tmp_path / which.replace("+", "p")
        tmp.mkdir()
        world = World(pi5) if which == "python" else CppWorld(pi5, otapi5["sdv-ota-pi5-test"], push_broker, tmp)
        with pytest.MonkeyPatch.context() as mp:
            pin_adb_image(mp, pi5)
            ph = Push(world, rel, pl, tmp, keys=tmp_path / "python" / "keys" if which == "c++" else None)
            have = {"ph": ph, "pi5": world, "monkeypatch": mp, "capsys": capsys}
            f(**{k: params[k] if k in params else have[k] for k in inspect.signature(f).parameters})
        dev = ph.fake.dev
        traces.append({"main": world.trace, "state": _state_files(ph, name in BY_STEP_ONLY), "sleeps": ph.clock.sleeps,
                       "device": (dev.files, dev.links, dev.pending, dev.trial, dev.marker, dev.ran, dev.restarts)})
        capsys.readouterr()
    for k in traces[0]:
        assert traces[0][k] == traces[1][k], k
    assert traces[0]["main"]


def test_cppc_the_lockstep_leaves_out_only_the_named_push_tests():
    for name in LOCKSTEP_NOT:
        assert "ph" in inspect.signature(globals()[name]).parameters, name


# --- push-verified, the hook's way in --------------------------------------------------------------------------------

@pytest.fixture
def cw(ph, pi5, otapi5, push_broker, tmp_path) -> CppWorld:
    return CppWorld(pi5, otapi5["sdv-ota-pi5-test"], push_broker, tmp_path)


def _frame_of(ph: Push) -> bytes:
    return _handover(ph.statement_file.read_bytes(), ph.statement_file.with_suffix(".sig").read_bytes())


EARLIER = b'{"image_id":null,"payload":null,"result":"applied"}'


def test_cppc_push_verified_applies_the_frames_statement_and_names_no_path_of_it(ph, cw, capsys):
    assert cw.verified(ph, _frame_of(ph)) == 0
    assert capsys.readouterr().out == "ota_pi5: applied\n"
    assert ph.fake.dev.files["a"]["statement.json"] == ph.statement_file.read_bytes()
    assert ph.fake.dev.files["a"]["statement.sig"] == ph.statement_file.with_suffix(".sig").read_bytes()
    assert ph.status() == {"image_id": "sha256:" + "4" * 64, "payload": ph.digest, "result": "applied"}
    assert ph.log()[0]["statement"] == "(handed over)"


@pytest.mark.parametrize("what,want", [("applied", "applied"), ("unarmed", "refused"), ("another payload", "refused"),
                                       ("no marker", "rolled-back")])
def test_cppc_push_verified_is_ota_pi5s_own_for_the_hook_call_for_call(what, want, pi5, rel, pl, otapi5, push_broker, tmp_path,
                                                                       monkeypatch):
    """ota_pi5.push_verified is the hook's push as it stood, the reference of the binary's push-verified: the same calls in
    the same order, state files, device and sleeps; its section's home paths are put under the home it is given."""
    if MISSING:
        pytest.skip("openssl Ed25519: " + MISSING)
    pin_adb_image(monkeypatch, pi5)
    seen = []
    for which in ("python", "cpp"):
        tmp = tmp_path / which
        tmp.mkdir()
        ph = Push(pi5, rel, pl, tmp, keys=tmp_path / "python" / "keys" if which == "cpp" else None)
        calls: List[Any] = []
        fake = ph.fake

        def recorded(cmd: Sequence[str], timeout: float, data: Optional[bytes] = None, fake: Any = fake,
                     calls: List[Any] = calls, own_adb: str = str(tmp / "bin" / "adb")) -> Tuple[int, str, str]:
            argv = [ADB if cmd[0] == own_adb else cmd[0]] + list(cmd[1:])
            calls.append((cmd[0], argv, data))
            return fake(argv, timeout, data)
        if what == "unarmed":
            ph.armed.unlink()
        elif what == "another payload":
            ph.statement_file = ph.put(ph.statement(companions=["sha256:" + "8" * 64]))
        elif what == "no marker":
            fake.dev.marker_after_restart = "0"
        if which == "python":
            section = {"serial_file": "~/" + str(_serial_file(ph).relative_to(tmp)), "adb": "~/bin/adb"}
            got = pi5.push_verified(ph.statement_file.read_bytes(), ph.statement_file.with_suffix(".sig").read_bytes(),
                                    str(ph.payload), section, json.loads(ph.manifest.read_text(encoding="utf-8")), ph.state,
                                    armed_marker=ph.armed, measurement_marker=ph.measurement, source_factory=lambda ph=ph: ph.source,
                                    docker=[DOCKER], proc=ph.proc, ip=IP, sys_net=ph.sys_net, home=str(tmp), run=recorded,
                                    wall=lambda ph=ph: _wall(ph.clock), clock=ph.clock, sleep=ph.clock.sleep)
            assert got == want and {c[0] for c in calls if c[1][0] == ADB} <= {str(tmp / "bin" / "adb")}
        else:
            ph.fake = recorded
            assert CppWorld(pi5, otapi5["sdv-ota-pi5-test"], push_broker, tmp).verified(ph, _frame_of(ph)) == int(want != "applied")
            ph.fake = fake
        dev = fake.dev
        seen.append({"calls": [c[1:] for c in calls], "state": _state_files(ph, False), "sleeps": ph.clock.sleeps,
                     "device": (dev.files, dev.links, dev.pending, dev.trial, dev.marker, dev.ran, dev.restarts)})
    for k in seen[0]:
        assert seen[0][k] == seen[1][k], k


def test_cppc_push_verified_while_the_lock_is_held_exits_3_and_writes_nothing(ph, cw, capsys):
    (ph.state / "pi5-status.json").write_bytes(EARLIER)
    fd = _hold(ph.state / "ota-pi5.lock")
    try:
        assert cw.verified(ph, _frame_of(ph)) == 3
    finally:
        os.close(fd)
    assert (ph.state / "pi5-status.json").read_bytes() == EARLIER and not (ph.state / "ota-pi5.jsonl").exists()
    cap = capsys.readouterr()
    assert (cap.out, cap.err) == ("", "") and ph.fake.calls == []


@pytest.mark.parametrize("what,reason", [
    ("link", "the lock ota-pi5.lock cannot be opened as a regular file (Too many levels of symbolic links)"),
    ("fifo", "the lock ota-pi5.lock is not a regular file"),
    ("status", "the earlier pi5-status.json cannot be removed (IsADirectoryError)"),
])
def test_cppc_push_verified_refused_before_the_earlier_status_is_removed_exits_3(ph, cw, capsys, what, reason):
    """Exit 1 tells the hook to read pi5-status.json: no refusal that leaves the earlier one standing may end there."""
    status = ph.state / "pi5-status.json"
    if what == "status":
        status.mkdir()
    else:
        status.write_bytes(EARLIER)
        lock = ph.state / "ota-pi5.lock"
        if what == "link":
            (ph.tmp / "elsewhere").write_bytes(b"")
            os.symlink(str(ph.tmp / "elsewhere"), str(lock))
        else:
            os.mkfifo(str(lock))
    assert cw.verified(ph, _frame_of(ph)) == 3
    assert ph.refusal() == ("lock", reason) and ph.fake.calls == []
    assert status.is_dir() if what == "status" else status.read_bytes() == EARLIER
    cap = capsys.readouterr()
    assert (cap.out, cap.err) == ("", "")


@pytest.mark.parametrize("what", ["a trailing byte", "a short signature", "another digest", "nothing"])
def test_cppc_push_verified_with_a_frame_refused_exits_2_and_writes_nothing(ph, cw, what):
    (ph.state / "pi5-status.json").write_bytes(EARLIER)
    good = _frame_of(ph)
    frame = {"a trailing byte": good + b"x", "a short signature": good[:-1], "nothing": b"",
             "another digest": good.replace(hashlib.sha256(ph.statement_file.read_bytes()).hexdigest().encode(), b"0" * 64)}[what]
    assert cw.verified(ph, frame) == 2
    assert [p.name for p in ph.state.iterdir()] == ["pi5-status.json"] and ph.fake.calls == []
    assert (ph.state / "pi5-status.json").read_bytes() == EARLIER


def test_cppc_push_verified_takes_no_after_reset(ph, cw):
    assert cw.verified(ph, _frame_of(ph), over={"--after-reset": "x"}) not in (0, 1)
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []


def test_cppc_push_verified_verifies_the_frames_statement_again(ph, cw):
    ph.put(ph.statement(), key=ph.other_key)
    assert cw.verified(ph, _frame_of(ph)) == 1
    assert ph.refusal()[0] == "statement" and ph.status()["result"] == "refused" and ph.fake.calls == []


@pytest.mark.parametrize("kind,value", [("int32", -3), ("int32", 0), ("int64", -3), ("int64", 0), ("uint32", 5), ("uint32", 0),
                                        ("uint64", 5), ("uint64", 0), ("float", -1.5), ("double", -1.0), ("double", 0.0),
                                        ("int32", 5), ("int64", 5), ("double", 1.0), ("bool", False)])
def test_cppc_a_speed_of_any_numeric_kind_is_parked_only_at_zero(ph, cw, kind, value):
    """The databroker's value names its kind; the lockstep's broker serves every number as a float. Backwards is not parked,
    nor is forwards in any kind, nor a bool (even False: it is no number)."""
    ph.source.speed = (kind, value)
    parked = kind != "bool" and value == 0
    assert cw.verified(ph, _frame_of(ph)) == int(not parked)
    assert [e["parked"] for e in ph.log() if e["event"] == "parked"] == [parked]
    if not parked:
        assert ph.refusal() == ("may-run", "the vehicle is not parked")
        assert ph.fake.calls == [] and ph.status()["result"] == "refused"


@pytest.mark.parametrize("age_ns,parked", [
    (0, True), (10 ** 9, True), (10 ** 9 + 1, False), (3600 * 10 ** 9, False), (-1, False), (None, False),
], ids=["now", "one-second", "just-older", "an-hour", "ahead-of-the-clock", "no-stamp"])
def test_cppc_a_zero_speed_is_parked_only_while_it_is_live(ph, cw, age_ns, parked):
    """The databroker keeps the last speed of a provider that ended: the 0 of a stop would read as parked while the car drives.
    ota_kuksa reads such a value as none, and the binary holds the same bound."""
    ph.source.age_ns = age_ns
    assert cw.verified(ph, _frame_of(ph)) == int(not parked)
    assert [e["parked"] for e in ph.log() if e["event"] == "parked"] == [parked]
    if not parked:
        assert ph.refusal() == ("may-run", "the vehicle is not parked")
        assert ph.fake.calls == [] and ph.status()["result"] == "refused"


SPEED, GEAR, ENGAGED = "Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.DualVm.DriveState.Engagement"
PARK, BRAKE = "Vehicle.Powertrain.Transmission.IsParkLockEngaged", "Vehicle.Chassis.ParkingBrake.IsEngaged"


@pytest.mark.parametrize("rule, over, leaf, took", [
    ("speed", {GEAR: [("int32", 1)]}, None, 0),
    ("standstill", {}, None, 10), ("secured", {}, None, 10), ("standstill", {ENGAGED: [("uint32", 1)]}, None, 10),
    ("secured", {ENGAGED: [("uint32", 1)]}, ENGAGED, 0), ("secured", {ENGAGED: [("uint32", 2)]}, ENGAGED, 0),
    ("standstill", {GEAR: [("int32", 1)]}, GEAR, 0), ("standstill", {GEAR: [("int32", -1)]}, GEAR, 0),
    ("standstill", {SPEED: [("float", 0.0)] * 10 + [("float", 0.5)]}, SPEED, 10),
    ("secured", {ENGAGED: [("uint32", 0)] * 4 + [("uint32", 1), ("uint32", 0)]}, ENGAGED, 4),
    ("held", {}, None, 10), ("held", {PARK: [("bool", False)]}, PARK, 0), ("held", {BRAKE: [("bool", False)]}, BRAKE, 0),
    ("held", {PARK: [("int32", 1)]}, PARK, 0), ("held", {PARK: [("int32", 0)]}, PARK, 0), ("held", {ENGAGED: [("uint32", 1)]}, ENGAGED, 0),
    ("held", {SPEED: [("float", 0.5)]}, SPEED, 0), ("held", {BRAKE: [("bool", True)] * 10 + [("bool", False)]}, BRAKE, 10)])
def test_cppc_the_rule_of_parked(ph, cw, rule, over, leaf, took):
    """--parked, as ota_lite.is_parked (test_the_rule_of_parked): the same leaves, the same times and the same line."""
    ph.source.seconds = dict({SPEED: [("float", 0.0)], GEAR: [("int32", 0)], ENGAGED: [("uint32", 0)], PARK: [("bool", True)],
                              BRAKE: [("bool", True)]}, **over)
    t = ph.clock.t
    assert cw.verified(ph, _frame_of(ph), over={"--parked": rule}) == int(leaf is not None)
    said = {"parked": leaf is None} if rule == "speed" else {"parked": True, "rule": rule} if leaf is None else \
        {"parked": False, "rule": rule, "leaf": leaf}
    [line] = [e for e in ph.log() if e["event"] == "parked"]
    assert {k: v for k, v in line.items() if k in ("parked", "rule", "leaf")} == said
    assert ph.clock.sleeps[:took] == [1.0] * took
    if leaf is not None:
        assert ph.refusal() == ("may-run", "the vehicle is not parked") and ph.fake.calls == [] and ph.clock.t == t + took


MARK = "Vehicle.DualVm.ParkState.Source"


@pytest.mark.parametrize("mark, bench, over, leaf", [
    ([("string", "simulated")], False, {}, PARK), ([("string", "simulated")], True, {}, None),
    ([("string", "simulated", 2 * 10 ** 9)], False, {}, PARK), ([("string", "simulated", 3 * 10 ** 9)], False, {}, None),
    ([("string", "simulated", -10 ** 9)], False, {}, PARK), ([("string", "vehicle")], False, {}, None), ([(None, None)], False, {}, None),
    ([("abort", None)], False, {}, PARK), ([("string", "")] * 4 + [("string", "simulated")], False, {}, PARK),
    ([("string", "simulated")], True, {BRAKE: [("bool", False)]}, BRAKE)])
def test_cppc_a_park_value_marked_simulated_is_taken_on_a_bench_only(ph, cw, mark, bench, over, leaf):
    """--bench, as ota_lite.reads_parked. The mark is always older than the value it is written before; one ahead of the clock counts, and
    one over MARK_MAX_AGE_S old is that of a writer that has ended."""
    ph.source.seconds = dict({SPEED: [("float", 0.0)], GEAR: [("int32", 0)], ENGAGED: [("uint32", 0)], PARK: [("bool", True)],
                              BRAKE: [("bool", True)], MARK: mark}, **over)
    assert cw.verified(ph, _frame_of(ph), over={"--parked": "held"}, flags=["--bench"] * bench) == int(leaf is not None)
    [line] = [e for e in ph.log() if e["event"] == "parked"]
    assert line["parked"] is (leaf is None) and line.get("leaf") == leaf


HOLD_WRITES = """
import sys, time
import grpc
from google.protobuf.timestamp_pb2 import Timestamp
from kuksa.val.v2 import types_pb2, val_pb2, val_pb2_grpc
stub = val_pb2_grpc.VALStub(grpc.insecure_channel(sys.argv[1]))
speed, gear, engaged, park, brake, mark = sys.argv[2:]
def put(path, t, **v):
    ts = Timestamp(seconds=t // 10 ** 9, nanos=t % 10 ** 9)
    stub.PublishValue(val_pb2.PublishValueRequest(signal_id=types_pb2.SignalID(path=path), data_point=types_pb2.Datapoint(
        timestamp=ts, value=types_pb2.Value(**v))), timeout=5)
while True:
    t = time.time_ns()
    for path, v in ((speed, {"float": 0.0}), (gear, {"int32": 0}), (engaged, {"uint32": 0}), (mark, {"string": "simulated"}), (park, {"bool": True}),
                    (brake, {"bool": True})):
        put(path, t, **v)
    print("ok", flush=True)
    time.sleep(0.05)
"""
ASKS = """
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import ota_kuksa, ota_lite
src = ota_kuksa.KuksaSource(sys.argv[2])
print([ota_lite.reads_parked(lambda: src, lambda *_a, **_kw: None, sys.argv[3], bench) for bench in (False, True)])
"""


@pytest.mark.parametrize("bench", [False, True], ids=["vehicle", "bench"])
def test_cppc_the_pinned_databroker_gives_a_simulated_cars_park_lock_that_counts_on_a_bench_only(ph, cw, databroker, bench, monkeypatch):  # noqa: F811
    """Values written with one time come back from the pinned databroker with the time each arrived. Neither ota-lite's reader nor the
    push may take the mark for an old one."""
    py = _grpc_python()
    writer = subprocess.Popen([py, "-I", "-B", "-c", HOLD_WRITES, databroker, SPEED, GEAR, ENGAGED, PARK, BRAKE, MARK], stdout=subprocess.PIPE)
    try:
        assert writer.stdout is not None and writer.stdout.readline() == b"ok\n"
        r = subprocess.run([py, "-B", "-c", ASKS, str(OTA_DIR), databroker, PARK], capture_output=True, text=True, timeout=60)
        assert r.returncode == 0 and r.stdout == "[False, True]\n", r.stderr[-1500:]
        monkeypatch.setitem(globals(), "_wall", lambda _clock: time.time())
        cw.verified(ph, _frame_of(ph), over={"--parked": "held", "--kuksa": databroker}, flags=["--bench"] * bench)
        said = [(e.get("parked"), e.get("leaf")) for e in ph.log() if e["event"] == "parked"]
        assert said == [(True, None) if bench else (False, PARK)], ph.log()[-6:]
    finally:
        writer.kill()
        writer.wait(30)


def test_cppc_a_leaf_the_databroker_lacks_is_not_parked(ph, cw):
    assert cw.verified(ph, _frame_of(ph), over={"--parked": "secured"}) == 1
    assert [e["error"] for e in ph.log() if e["event"] == "speed-error"] == ["NOT_FOUND"]
    assert ph.refusal() == ("may-run", "the vehicle is not parked") and ph.fake.calls == []


def test_the_push_holds_the_manifests_rule_of_parked(ph, pi5, monkeypatch):
    asked: List[str] = []
    monkeypatch.setattr(pi5.ota_lite, "is_parked", lambda _s, _l, rule, _sleep, _seconds, _bench: asked.append(rule) or True)
    m = json.loads(ph.manifest.read_text(encoding="utf-8"))
    for rule in ("speed", "secured"):
        ph.manifest.write_text(json.dumps(dict(m, ota=dict(m["ota"], parked=rule))), encoding="utf-8")
        ph.run()
    assert asked == ["speed", "secured"]


@pytest.mark.parametrize("drop", ["--test-key", "--test-key-pin", "--armed", "--measurement", "--kuksa", "--serial-file", "--repo",
                                  "--home", "--docker", "--ip", "--proc", "--sys-net"])
def test_cppc_push_verified_without_one_of_its_options_is_a_usage_error(ph, cw, drop, capsys):
    """Nothing the hook hands over has a silent default on this path."""
    assert cw.verified(ph, _frame_of(ph), drop=drop) == 2
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []
    assert capsys.readouterr().err == "ota_pi5: usage: the command line does not parse: see --help\n"


@pytest.mark.parametrize("over", [{"--serial": SERIAL}, {"--statement": "/a/statement.json"}, {"--test-key-pin": "x"},
                                  {"--test-key-pin": "A" * 64}, {"--test-key-pin": "0" * 63}, {"--parked": "Speed"}],
                         ids=["a-serial", "a-statement", "a-pin-off-its-form", "a-pin-in-upper-case", "a-short-pin", "a-parked-rule"])
def test_cppc_push_verified_takes_no_serial_no_statement_and_no_bad_pin(ph, cw, over, capsys):
    """The serial comes in a file and the statement in the frame: neither on the command line, which any user can read."""
    assert cw.verified(ph, _frame_of(ph), over=over) == 2
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []
    err = capsys.readouterr().err
    assert err.startswith("ota_pi5: usage: ") and SERIAL.split(":")[0] not in err, err


@pytest.mark.parametrize("over", [{"--adb": "orin-adb"}, {"--ip": "./ip"}, {"--docker": "docker"}, {"--adb": ""}],
                         ids=["adb", "ip", "docker", "adb-empty"])
def test_cppc_a_tool_that_is_no_absolute_path_is_a_usage_error_with_no_call(ph, cw, over, capsys):
    """nothing is looked up on a PATH here: the hook hands over absolute paths or the push does not start."""
    assert cw.verified(ph, _frame_of(ph), over=over) == 2
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []
    assert capsys.readouterr().err == "ota_pi5: usage: --adb, --ip and --docker name absolute paths\n"


@pytest.mark.parametrize("image", ["sha256:xyz", "sha256:" + "8" * 63, "sha256:" + "8" * 65, "sha256:" + "A" * 64, "8" * 71, ""],
                         ids=["not-hex", "63", "65", "upper-case", "no-prefix", "empty"])
def test_cppc_an_adb_image_outside_its_form_is_a_usage_error_with_no_call(ph, cw, image, capsys):
    """the pin the hook read is checked in its form before the push compares a running server with it."""
    assert cw.verified(ph, _frame_of(ph), over={"--adb-image": image}) == 2
    assert ph.fake.calls == [] and list(ph.state.iterdir()) == []
    assert capsys.readouterr().err == "ota_pi5: usage: --adb-image is not sha256:<64 hex>\n"


# run_cmd's three ends other than an exit status, with real programs in place of the shim (which always answers
# with a status): killed by a signal, not startable, and past its bound. The reference is ota_pi5.default_runner.
REAL_TOOLS = {
    "killed": ("#!/bin/sh\nkill -9 $$\n", 0o755, -9),
    "cannot-start": ("#!/bin/sh\nexit 0\n", 0o644, 127),
    "hangs": ("#!/bin/sh\nexec sleep 600\n", 0o755, 124),
}


@pytest.mark.parametrize("what", list(REAL_TOOLS))
def test_cppc_a_tool_that_is_killed_cannot_start_or_hangs_is_read_as_the_references_runner_reads_it(
        what, pi5, rel, pl, otapi5, push_broker, tmp_path, monkeypatch):
    """docker ps is the push's first tool call: the push refuses at may-run naming the exit status, which is -N for a signal,
    127 for a program that cannot start and 124 past the bound (QUERY_S: the reference's is shortened, the binary's is 30 s)."""
    if MISSING:
        pytest.skip("openssl Ed25519: " + MISSING)
    pin_adb_image(monkeypatch, pi5)
    body, mode, rc = REAL_TOOLS[what]
    seen = []
    for which in ("python", "cpp"):
        tmp = tmp_path / which
        tmp.mkdir()
        ph = Push(pi5, rel, pl, tmp, keys=tmp_path / "python" / "keys" if which == "cpp" else None)
        script = tmp / "docker"
        script.write_text(body, encoding="ascii")
        os.chmod(str(script), mode)
        if which == "python":
            def run(cmd: Sequence[str], timeout: float, data: Optional[bytes] = None, fake: Any = ph.fake,
                    script: Path = script) -> Tuple[int, str, str]:
                return pi5.default_runner(cmd, timeout, data) if cmd[0] == str(script) else fake(cmd, timeout, data)
            with monkeypatch.context() as mp:
                if what == "hangs":
                    mp.setattr(pi5, "QUERY_S", 0.5)
                got = pi5.main(ph.argv(**{"--docker": str(script)}), run=run, source_factory=lambda ph=ph: ph.source,
                               clock=ph.clock, sleep=ph.clock.sleep)
        else:
            got = CppWorld(pi5, otapi5["sdv-ota-pi5-test"], push_broker, tmp).verified(ph, _frame_of(ph), over={"--docker": str(script)})
        seen.append((got, ph.refusal(), ph.status(), ph.fake.adb_rest()))
    assert seen[0] == seen[1]
    assert seen[0][:2] == (1, ("may-run", "docker ps failed (exit %d): whether the bridge's sink runs cannot be read" % rc))
    assert seen[0][2]["result"] == "refused" and seen[0][3] == []
