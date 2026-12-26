"""test_sdv_ota_pi5_device.py -- the Pi 5's side of the OTA payload: the Ed25519 verifier and the launcher (sdv/ota/pi5).

What it holds:
  * the verifier, sdv_ota_verify.c, built with gcc in pytest's tmp dir against the test-only shim onto OpenSSL 3
    (tests/fixtures/ota-pi5/boringssl_shim.c, which gives BoringSSL's ED25519_verify), with its slot root and key
    directory set to tmp directories at compile time; nothing is built inside the repo. `verify SLOT FINGERPRINT`
    passes only when statement.json (the canonical bytes) and statement.sig verify under the key of the statement's
    own kind (each key verifies its kind only), payload.lst's sha256 is one of the statement's companions, each listed
    file's sha256 matches, no unlisted file is in the slot and FINGERPRINT starts with the list's prefix; it prints the
    vhal rows. Each refusal is one line on stderr and exit 1 (never the fingerprint), usage exit 2. `activate` runs
    verify first, then writes `pending`, `previous` and `current`, each by rename(2) of a new name (read here from the
    directory's inotify events); `confirm` and `rollback` as sdv_ota_verify.c's header says;
  * the launcher, sdv-ota-launch.sh, under dash, bash and, where it is installed, mksh (Android's shell), with stub getprop,
    setprop and log and a stub verifier: a trial never
    confirmed is rolled back at the next start, a pending slot gets its one trial and is not run when that trial cannot be
    marked, the first of current and previous
    that verifies runs, else the vendor copy; the marker vendor.sdv.units_restored is set to 0 and vendor.sdv.ota_slot
    to none at the top, before `trial` is written, and vendor.sdv.ota_slot to the slot (or `vendor`) just before exec;
  * the init .rc and Android.bp, as text.

The verifier and launcher tests skip on Windows, and the verifier's when gcc, openssl/evp.h or an openssl CLI with
Ed25519 is absent; in WSL they run. Keys and signatures are made in pytest's tmp dir. Every fingerprint and
digest here is made up.

Does not demonstrate: the binary built in the AOSP tree against BoringSSL, on the AVD's ABI or on the Pi 5; Android's
own build of mksh, its toybox or init; SELinux enforcing; any timing.
"""
from __future__ import annotations

import ctypes
import hashlib
import importlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[1]
OTA_DIR = ROOT / "sdv" / "ota"
PI5 = OTA_DIR / "pi5"
SOURCE = PI5 / "sdv_ota_verify.c"
SHIM = ROOT / "tests" / "fixtures" / "ota-pi5" / "boringssl_shim.c"
LAUNCHER = PI5 / "sdv-ota-launch.sh"
RC = PI5 / "init.sdv_ota_launch.rc"
BP = PI5 / "Android.bp"

PREFIX = "sdvtest/aosp_rpi5_car/rpi5:"
FP = PREFIX + "15/TEST.991231.001/1:userdebug/test-keys"
NOW = "2099-01-02T03:04:05Z"                  # the Orin's time, as activate is given it
ROW1, ROW2 = "0x1140050e", "0x11400600"          # ascending
MARKER = "vendor.sdv.units_restored"
SLOT_PROP = "vendor.sdv.ota_slot"
SPKI = bytes.fromhex("302a300506032b6570032100")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _release() -> Any:
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    if str(OTA_DIR) not in sys.path:
        sys.path.insert(0, str(OTA_DIR))
    try:
        return importlib.import_module("release")
    finally:
        sys.dont_write_bytecode = saved


def _why_not_built() -> str:
    if os.name != "posix":
        return "the verifier is built and run on POSIX only (WSL)"
    gcc = shutil.which("gcc")
    if gcc is None:
        return "gcc is not on PATH"
    probe = subprocess.run([gcc, "-fsyntax-only", "-x", "c", "-"], input=b"#include <openssl/evp.h>\n",
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    if probe.returncode != 0:
        return "openssl/evp.h is not found"
    exe = shutil.which("openssl")
    if exe is None:
        return "openssl is not on PATH"
    out = subprocess.run([exe, "list", "-public-key-algorithms"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if not subprocess.run([exe, "version"], stdout=subprocess.PIPE, timeout=60).stdout.startswith(b"OpenSSL 3.") \
            or b"ED25519" not in out.stdout.upper():
        return "this openssl lacks Ed25519 (OpenSSL >= 3.0)"
    return ""


WHY = _why_not_built()
posix_only = pytest.mark.skipif(os.name != "posix", reason="the launcher runs under a POSIX sh (WSL)")


class Verifier:
    """The verifier built once for the module, its slot root and key directory, three keys."""

    def __init__(self, tmp: Path) -> None:
        self.rel = _release()
        self.tmp = tmp
        self.root = tmp / "data-vendor-sdv-ota"
        self.keys = tmp / "vendor-etc-sdv-ota"
        self.priv = tmp / "private"
        self.root.mkdir()
        self.keys.mkdir()
        self.priv.mkdir()
        self.bin = tmp / "sdv-ota-verify"
        cmd = ["gcc", "-O1", "-Wall", "-Wextra", "-Werror", "-D", 'SDV_OTA_ROOT="%s"' % self.root,
               "-D", 'SDV_OTA_KEYS="%s"' % self.keys, "-o", str(self.bin), str(SOURCE), str(SHIM), "-lcrypto"]
        done = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=300)
        assert done.returncode == 0, done.stdout.decode("utf-8", "replace")
        self.key: Dict[str, Path] = {}
        self.der: Dict[str, bytes] = {}
        for name in ("test", "release", "other"):
            key = self.priv / (name + ".pem")
            subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True,
                           timeout=60)
            os.chmod(str(key), 0o600)
            der = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-outform", "DER"], check=True,
                                 capture_output=True, timeout=60).stdout
            assert len(der) == 44 and der.startswith(SPKI)
            self.key[name], self.der[name] = key, der

    def reset(self) -> None:
        shutil.rmtree(str(self.root))
        self.root.mkdir()
        for p in self.keys.iterdir():
            p.unlink()
        (self.keys / "test-ed25519.der").write_bytes(self.der["test"])
        (self.keys / "release-ed25519.der").write_bytes(self.der["release"])

    def lst(self, files: Sequence[Tuple[str, bytes]], run: str = "run.sh", vhal: Sequence[str] = (ROW1, ROW2),
            prefix: str = PREFIX) -> bytes:
        lines = ["sdv-pi5-payload/1", "fingerprint " + prefix] + ["vhal " + v for v in vhal]
        lines += ["file %s %s" % (_sha(d), n) for n, d in files] + ["run " + run]
        return ("\n".join(lines) + "\n").encode("ascii")

    def statement(self, companions: List[str], test: bool = True, **over: Any) -> Dict[str, Any]:
        st: Dict[str, Any] = {
            "statement": "sdv-ota-release/1", "app": "hard-brake-hazard", "version": "1.3.0",
            "image_id": "sha256:" + "4" * 64, "manifest_digest": "sha256:" + "5" * 64, "arch": "arm64", "host_role": "orin",
            "compat": {"l4t": "R39.2.1", "vss_generation_digest": "sha256:" + "6" * 64, "ota_lite_min": "1.1.0"},
            "allowed_scenarios": ["s42"], "sequence": 1, "companions": companions, "not_after": "2099-12-31T00:00:00Z"}
        if test:
            st["test"] = True
        else:
            st["cloud_gate"] = {"record": "20991231-ota-s1", "run_id": "run-1"}
            st["compat"]["ota_lite_min"] = "1.3.0"
            st["companion_gates"] = [{"companion": c, "record": "20991231-payload", "run_id": "run-1"} for c in companions]
        st.update(over)
        return st

    def sign(self, data: bytes, kind: str) -> bytes:
        return self.rel.sign_bytes(data, self.key[kind], workdir=str(self.tmp))

    def slot(self, slot: str = "a", files: Sequence[Tuple[str, bytes]] = (("run.sh", b"echo run\n"),),
             lst: Optional[bytes] = None, test: bool = True, key: Optional[str] = None, data: Optional[bytes] = None,
             companions: Optional[List[str]] = None, **over: Any) -> Path:
        d = self.root / slot
        d.mkdir(parents=True)
        for name, body in files:
            (d / name).write_bytes(body)
        lst = lst if lst is not None else self.lst(files)
        (d / "payload.lst").write_bytes(lst)
        if data is None:
            data = self.rel.canonical(self.statement(companions if companions is not None else ["sha256:" + _sha(lst)],
                                                     test, **over))
        (d / "statement.json").write_bytes(data)
        (d / "statement.sig").write_bytes(self.sign(data, key or ("test" if test else "release")))
        return d

    def run(self, *args: str, env: Optional[Dict[str, str]] = None) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([str(self.bin)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              timeout=60, env=env)

    def link(self, name: str) -> Optional[str]:
        p = self.root / name
        return os.readlink(str(p)) if os.path.islink(str(p)) else None


@pytest.fixture(scope="module")
def built(tmp_path_factory: Any) -> Verifier:
    if WHY:
        pytest.skip(WHY)
    return Verifier(tmp_path_factory.mktemp("verify"))


@pytest.fixture
def v(built: Verifier) -> Verifier:
    built.reset()
    return built


def refused(p: "subprocess.CompletedProcess[str]") -> str:
    assert p.returncode == 1, (p.returncode, p.stdout, p.stderr)
    assert p.stdout == ""
    lines = p.stderr.splitlines()
    assert len(lines) == 1 and p.stderr.endswith("\n"), p.stderr
    assert FP not in p.stderr
    return lines[0]


# --- verify -------------------------------------------------------------------------------------------------------------

def test_verify_passes_and_prints_the_rows(v):
    v.slot("a")
    p = v.run("verify", "a", FP)
    assert (p.returncode, p.stdout, p.stderr) == (0, ROW1 + "\n" + ROW2 + "\n", "")


def test_verify_of_a_list_with_no_rows_prints_nothing(v):
    files = (("run.sh", b"echo run\n"),)
    v.slot("b", files=files, lst=v.lst(files, vhal=()))
    p = v.run("verify", "b", FP)
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")


@pytest.mark.parametrize("byte", [0, 31, 63])
def test_a_flipped_signature_is_refused(v, byte):
    d = v.slot("a")
    sig = bytearray((d / "statement.sig").read_bytes())
    sig[byte] ^= 0x40
    (d / "statement.sig").write_bytes(bytes(sig))
    assert "signature" in refused(v.run("verify", "a", FP))


def test_a_signature_of_63_or_65_bytes_is_refused(v):
    d = v.slot("a")
    sig = (d / "statement.sig").read_bytes()
    (d / "statement.sig").write_bytes(sig[:63])
    refused(v.run("verify", "a", FP))
    (d / "statement.sig").write_bytes(sig + b"\0")
    refused(v.run("verify", "a", FP))


def test_a_changed_statement_byte_is_refused(v):
    d = v.slot("a")
    data = (d / "statement.json").read_bytes()
    (d / "statement.json").write_bytes(data.replace(b'"sequence":1', b'"sequence":2'))
    assert "signature" in refused(v.run("verify", "a", FP))


@pytest.mark.parametrize("test,key,ok", [
    (True, "test", True), (False, "release", True),
    (True, "release", False), (False, "test", False), (True, "other", False), (False, "other", False),
])
def test_each_key_verifies_its_own_kind_only(v, test, key, ok):
    v.slot("a", test=test, key=key)
    p = v.run("verify", "a", FP)
    if ok:
        assert p.returncode == 0, p.stderr
    else:
        refused(p)


def test_a_missing_key_file_verifies_nothing_of_its_kind(v):
    v.slot("a")
    (v.keys / "test-ed25519.der").unlink()
    refused(v.run("verify", "a", FP))
    v.reset()
    v.slot("a", test=False)
    (v.keys / "test-ed25519.der").unlink()
    assert v.run("verify", "a", FP).returncode == 0           # a release's payload, on a board that holds the release key alone
    v.reset()
    v.slot("a", test=False, key="test")
    refused(v.run("verify", "a", FP))                         # and under no other key


@pytest.mark.parametrize("body", [b"", b"\0" * 44, SPKI + b"\0" * 31, SPKI + b"\0" * 33])
def test_a_key_file_that_is_no_44_byte_ed25519_der_is_refused(v, body):
    v.slot("a")
    (v.keys / "release-ed25519.der").write_bytes(body)
    assert "key" in refused(v.run("verify", "a", FP))


def test_a_payload_that_is_no_companion_is_refused(v):
    v.slot("a", companions=["sha256:" + "7" * 64])
    assert "companion" in refused(v.run("verify", "a", FP))


def test_a_payload_among_several_companions_passes(v):
    files = (("run.sh", b"echo run\n"),)
    digest = "sha256:" + _sha(v.lst(files))
    v.slot("a", companions=["sha256:" + "0" * 64, digest, "sha256:" + "f" * 64])
    assert v.run("verify", "a", FP).returncode == 0


def test_a_changed_listed_file_is_refused(v):
    d = v.slot("a", files=(("run.sh", b"echo run\n"), ("units.conf", b"x 1\n")))
    (d / "units.conf").write_bytes(b"x 2\n")
    assert "sha256" in refused(v.run("verify", "a", FP))


def test_a_missing_listed_file_is_refused(v):
    d = v.slot("a", files=(("run.sh", b"echo run\n"), ("units.conf", b"x 1\n")))
    (d / "units.conf").unlink()
    refused(v.run("verify", "a", FP))


@pytest.mark.parametrize("what", ["file", "dotfile", "directory"])
def test_an_unlisted_file_in_the_slot_is_refused(v, what):
    d = v.slot("a")
    if what == "directory":
        (d / "sub").mkdir()
    else:
        (d / ("extra" if what == "file" else ".hidden")).write_bytes(b"")
    assert "unlisted" in refused(v.run("verify", "a", FP))


def test_a_listed_file_that_is_a_link_is_refused(v):
    d = v.slot("a", files=(("run.sh", b"echo run\n"), ("units.conf", b"x 1\n")))
    (v.tmp / "real.conf").write_bytes(b"x 1\n")
    (d / "units.conf").unlink()
    os.symlink(str(v.tmp / "real.conf"), str(d / "units.conf"))
    refused(v.run("verify", "a", FP))


def test_a_slot_that_is_a_link_is_refused(v):
    v.slot("b")
    os.symlink("b", str(v.root / "a"))
    refused(v.run("verify", "a", FP))


def test_a_wrong_fingerprint_is_refused(v):
    v.slot("a")
    assert "fingerprint" in refused(v.run("verify", "a", "other/aosp_rpi4/rpi4:15/X/1:user/release-keys"))


@pytest.mark.parametrize("fp", ["x" + FP, "15/" + PREFIX, PREFIX[:-1], ""])
def test_a_fingerprint_must_start_with_the_prefix(v, fp):
    v.slot("a")
    assert "fingerprint" in refused(v.run("verify", "a", fp))


def test_the_exact_prefix_as_the_whole_fingerprint_passes(v):
    v.slot("a")
    assert v.run("verify", "a", PREFIX).returncode == 0


def _canon_bad(v: Verifier, digest: str) -> List[Any]:
    st = v.statement(["sha256:" + digest])
    good = v.rel.canonical(st)
    return [
        pytest.param(json.dumps(st, sort_keys=True, indent=1).encode("ascii"), id="indented"),
        pytest.param(json.dumps(st, sort_keys=True).encode("ascii"), id="spaces"),
        pytest.param(json.dumps(st, separators=(",", ":")).encode("ascii"), id="unsorted"),
        pytest.param(good + b"\n", id="trailing-newline"),
        pytest.param(good.replace(b'"test":true', b'"test":false'), id="test-false"),
        pytest.param(good.replace(b'"sdv-ota-release/1"', b'"sdv-ota-release/2"'), id="other-format"),
        pytest.param(v.rel.canonical({k: x for k, x in st.items() if k != "statement"}), id="no-statement-key"),
        pytest.param(good.replace(b'"sequence":1', b'"sequence":1.0'), id="float"),
        pytest.param(good.replace(b'"sequence":1', b'"sequence":01'), id="leading-zero"),
        pytest.param(good.replace(b'"app":"hard-brake-hazard"', b'"app":"hard\\u002dbrake-hazard"'), id="needless-escape"),
        pytest.param(good.replace(b'"companions":["', b'"companions":["sha256:00",'), id="companion-short"),
        pytest.param(good.replace(b'"companions":[', b'"companions":{"x":').replace(digest.encode() + b'"]', digest.encode() + b'"}'),
                     id="companions-object"),
        pytest.param(good[:-1], id="truncated"),
        pytest.param(good.replace(b'"app":"hard-brake-hazard"', b'"app":"hard-brake-hazard","app":"x"'), id="duplicate-key"),
        pytest.param(b"[" + good + b"]", id="array"),
        pytest.param(good.replace(b'"app":"hard-brake-hazard"', b'"app":"hard-brake-h\\u00E9"'), id="escape-upper-case-hex"),
        pytest.param(good.replace(b'"app":"hard-brake-hazard"', b'"app":"hard-brake-h\\u0041"'), id="escape-of-a-printable-char"),
        pytest.param(good.replace(b'"app":"hard-brake-hazard"', b'"app":"hard-brake\x7fhazard"'), id="raw-byte-7f"),
        pytest.param(good.replace(b'"sequence":1', b'"sequence":-0'), id="minus-zero"),
        pytest.param(good.replace(b'"sequence":1', b'"sequence":1e3'), id="exponent"),
        pytest.param(good.replace(b'"version":', b'"vers\\tion":'), id="key-with-an-escape"),
        pytest.param(b"{}", id="empty-object"),
        pytest.param(good.replace(digest.encode(), digest.upper().encode()), id="companion-upper-case-hex"),
        pytest.param(good.replace(digest.encode() + b'"', digest.encode() + b'0"'), id="companion-longer"),
        pytest.param(good[:-1] + b',"zz":' + b"[" * 17 + b"]" * 17 + b"}", id="depth-17-arrays"),
        # one byte put in, taken out or changed, each where a reader that went on after a fault would still end well
        pytest.param(good.replace(b'"allowed_scenarios":["s42"]', b'"allowed_scenarios":[,"s42"]'), id="array-opens-with-a-comma"),
        pytest.param(good[:-1] + b',"zz":[[1,]}', id="inner-array-ends-with-a-comma-and-the-outer-is-not-closed"),
        pytest.param(good.replace(digest.encode() + b'"]', digest.encode() + b'",]'), id="companions-end-with-a-comma"),
        pytest.param(good.replace(digest.encode() + b'"]', digest.encode() + b'",'), id="companions-not-closed"),
        pytest.param(good.replace(b'"},"host_role"', b'",,"host_role"'), id="object-not-closed"),
        pytest.param(good[:-3] + b'\\"}', id="string-ends-in-a-backslash"),
        pytest.param(good[:-1] + b',"zz":[[1,[2]],{"k":[true,false,null}]}', id="inner-array-not-closed"),
        pytest.param(good[:-1] + b',"zz":[[1,[2]],{"k":[true,false,null]]}', id="inner-object-not-closed"),
    ]


def test_a_statement_outside_the_canonical_form_is_refused_even_when_signed(v):
    files = (("run.sh", b"echo run\n"),)
    digest = _sha(v.lst(files))
    for case in _canon_bad(v, digest):
        v.reset()
        v.slot("a", files=files, data=case.values[0])
        p = v.run("verify", "a", FP)
        assert p.returncode == 1, case.id
        assert "canonical form" in refused(p), case.id


def test_a_statement_with_16_nested_arrays_passes_so_17_is_refused_for_its_depth(v):
    files = (("run.sh", b"echo run\n"),)
    digest = _sha(v.lst(files))
    good = v.rel.canonical(v.statement(["sha256:" + digest]))
    v.slot("a", files=files, data=good[:-1] + b',"zz":' + b"[" * 16 + b"]" * 16 + b"}")
    assert v.run("verify", "a", FP).returncode == 0


def test_a_statement_with_escapes_in_strings_passes_when_canonical(v):
    files = (("run.sh", b"echo run\n"),)
    digest = "sha256:" + _sha(v.lst(files))
    st = v.statement([digest], version="1.3.0")
    st["allowed_scenarios"] = ["s42"]
    data = v.rel.canonical(dict(st, note_free="a\"b\\c\ndé"))
    v.slot("a", files=files, data=data)
    assert v.run("verify", "a", FP).returncode == 0


def test_a_statement_over_64_kib_is_refused(v):
    files = (("run.sh", b"echo run\n"),)
    digest = "sha256:" + _sha(v.lst(files))
    data = v.rel.canonical(v.statement([digest], zz="x" * (64 * 1024)))
    v.slot("a", files=files, data=data)
    assert "65536" in refused(v.run("verify", "a", FP))


def _lst_bad(v: Verifier) -> List[Any]:
    """Lists outside the format. The reserved names stand after b.conf, so the names ascend and only their being reserved
    refuses them."""
    f1, f2 = ("a.sh", b"1\n"), ("b.conf", b"2\n")
    h1, h2 = _sha(f1[1]), _sha(f2[1])
    head = ["sdv-pi5-payload/1", "fingerprint " + PREFIX]
    tail = ["file %s a.sh" % h1, "file %s b.conf" % h2, "run a.sh"]

    def w(lines: List[str]) -> bytes:
        return ("\n".join(lines) + "\n").encode("ascii")
    return [
        pytest.param(w(head + ["vhal " + ROW2, "vhal " + ROW1] + tail), id="vhal-descending"),
        pytest.param(w(head + ["vhal " + ROW1, "vhal " + ROW1] + tail), id="vhal-repeated"),
        pytest.param(w(head + ["file %s b.conf" % h2, "file %s a.sh" % h1, "run a.sh"]), id="names-descending"),
        pytest.param(w([head[0], "vhal " + ROW1, head[1]] + tail), id="fingerprint-after-vhal"),
        pytest.param(w(head + ["run a.sh"] + tail[:2]), id="run-first"),
        pytest.param(w(head + ["file %s a/x.sh" % h1, tail[1], "run a/x.sh"]), id="name-with-slash"),
        pytest.param(w(head + ["file %s .a.sh" % h1, tail[1], "run .a.sh"]), id="leading-dot"),
        pytest.param(w(head + [tail[1], "file %s statement.json" % h1, "run b.conf"]), id="reserved-name"),
        pytest.param(w(head + tail[:2] + ["run c.sh"]), id="run-unlisted"),
        pytest.param(w(head + tail).replace(b"\n", b"\r\n"), id="crlf"),
        pytest.param(w(head + tail)[:-1], id="no-final-lf"),
        pytest.param(w(head + ["vhal 0x1140050E"] + tail), id="vhal-upper"),
        pytest.param(w(["sdv-pi5-payload/2"] + head[1:] + tail), id="header"),
        pytest.param(w(head + tail + ["run b.conf"]), id="two-runs"),
        pytest.param(w(head + ["file %s %s" % (h1, "a" * 65), tail[1], "run " + "a" * 65]), id="name-65-chars"),
        pytest.param(w([head[0], "fingerprint " + "p" * 129] + tail), id="prefix-129-chars"),
        pytest.param(w([head[0], "fingerprint a b"] + tail), id="prefix-with-a-space"),
        pytest.param(w(head + ["vhal 0x1234567"] + tail), id="vhal-seven-digits"),
        pytest.param(w(head + ["file %s a.sh" % h1[:63], tail[1], tail[2]]), id="hash-63-hex"),
        pytest.param(w(head + ["file %s  a.sh" % h1, tail[1], tail[2]]), id="two-spaces"),
        pytest.param(w(head + [tail[1], "file %s statement.sig" % h1, "run b.conf"]), id="reserved-signature"),
        pytest.param(w(head + [""] + tail), id="blank-before-files"),
        pytest.param(w(head + tail[:2] + [""] + tail[2:]), id="blank-before-run"),
        pytest.param(w(head + tail[:2] + ["run A.sh"]), id="run-other-case"),
        pytest.param(w(head + tail) + b" ", id="a-space-after-the-final-lf"),
        pytest.param(w([head[0], " " + head[1][1:]] + tail), id="fingerprint-line-misnamed"),
        pytest.param(w(head + ["vhal  " + ROW1[1:]] + tail), id="vhal-space-for-its-0"),
        pytest.param(w(head + ["file %s0a.sh" % h1, tail[1], tail[2]]), id="file-no-space-after-the-hash"),
    ]


def test_a_list_outside_its_format_is_refused(v):
    files = (("a.sh", b"1\n"), ("b.conf", b"2\n"))
    for case in _lst_bad(v):
        v.reset()
        v.slot("a", files=files, lst=case.values[0])
        p = v.run("verify", "a", FP)
        assert p.returncode == 1, case.id
        assert "outside its format" in refused(p), case.id


def test_a_list_of_17_files_is_refused_and_of_16_passes(v):
    files = tuple(("f%02d" % i, b"%d\n" % i) for i in range(17))
    v.slot("a", files=files, lst=v.lst(files, run="f00"))
    assert "16" in refused(v.run("verify", "a", FP))
    v.reset()
    v.slot("a", files=files[:16], lst=v.lst(files[:16], run="f00"))
    assert v.run("verify", "a", FP).returncode == 0


def test_a_file_over_1_mib_is_refused(v):
    files = (("run.sh", b"\0" * (1024 * 1024 + 1)),)
    v.slot("a", files=files)
    assert "1048576" in refused(v.run("verify", "a", FP))


@pytest.mark.parametrize("args", [[], ["verify"], ["verify", "a"], ["verify", "c", FP], ["verify", "../a", FP], ["verify", "", FP],
                                  ["activate", "a"], ["confirm", "x"], ["rollback", "x"], ["nonsense"],
                                  ["verify", "a", FP, "extra"]])
def test_usage_is_exit_2(v, args):
    p = v.run(*args)
    assert p.returncode == 2 and p.stdout == "" and p.stderr.startswith("usage")


# --- activate, confirm, rollback ----------------------------------------------------------------------------------------

def test_activate_writes_pending_previous_and_current(v):
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    p = v.run("activate", "b", FP, NOW)
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    assert (v.root / "pending").read_bytes() == b"b\n"
    assert (v.link("current"), v.link("previous")) == ("b", "a")
    assert not (v.root / "trial").exists()
    assert sorted(os.listdir(str(v.root))) == ["a", "b", "current", "pending", "previous"]


def test_activate_with_no_current_leaves_previous_unset(v):
    v.slot("a")
    assert v.run("activate", "a", FP, NOW).returncode == 0
    assert (v.link("current"), v.link("previous")) == ("a", None)
    assert (v.root / "pending").read_bytes() == b"a\n"


@pytest.mark.parametrize("fault", ["signature", "fingerprint", "extra-file", "no-slot"])
def test_activate_runs_verify_first_and_changes_nothing_when_it_fails(v, fault):
    v.slot("a")
    if fault != "no-slot":
        d = v.slot("b")
        if fault == "signature":
            sig = bytearray((d / "statement.sig").read_bytes())
            sig[5] ^= 1
            (d / "statement.sig").write_bytes(bytes(sig))
        if fault == "extra-file":
            (d / "extra").write_bytes(b"")
    os.symlink("a", str(v.root / "current"))
    before = sorted(os.listdir(str(v.root)))
    refused(v.run("activate", "b", "other/x:1" if fault == "fingerprint" else FP, NOW))
    assert sorted(os.listdir(str(v.root))) == before
    assert v.link("current") == "a"


def test_activate_refuses_the_current_slot(v):
    v.slot("a")
    os.symlink("a", str(v.root / "current"))
    refused(v.run("activate", "a", FP, NOW))
    assert not (v.root / "pending").exists() and v.link("previous") is None


def test_activate_refuses_a_current_link_naming_no_slot(v):
    v.slot("b")
    os.symlink("../elsewhere", str(v.root / "current"))
    refused(v.run("activate", "b", FP, NOW))
    assert v.link("current") == "../elsewhere"


IN_MOVED_FROM, IN_MOVED_TO, IN_CREATE, IN_DELETE = 0x40, 0x80, 0x100, 0x200


def _events(directory: Path, act: Any) -> List[Tuple[str, str]]:
    """The (event, name) pairs inotify reports in `directory` while `act` runs: CREATE, DELETE, MOVED_FROM, MOVED_TO."""
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK)
    assert fd >= 0
    try:
        wd = libc.inotify_add_watch(fd, str(directory).encode(), IN_MOVED_FROM | IN_MOVED_TO | IN_CREATE | IN_DELETE)
        assert wd >= 0
        act()
        data = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except BlockingIOError:
                break
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    out, i = [], 0
    names = {IN_MOVED_FROM: "MOVED_FROM", IN_MOVED_TO: "MOVED_TO", IN_CREATE: "CREATE", IN_DELETE: "DELETE"}
    while i < len(data):
        _wd, mask, _cookie, n = struct.unpack_from("iIII", data, i)
        name = data[i + 16:i + 16 + n].rstrip(b"\0").decode("ascii", "replace")
        i += 16 + n
        for bit, label in names.items():
            if mask & bit:
                out.append((label, name))
    return out


def test_activate_switches_each_link_by_rename_never_by_unlink_and_link(v):
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    os.symlink("b", str(v.root / "previous"))
    ev = _events(v.root, lambda: v.run("activate", "b", FP, NOW))
    for name in ("current", "previous", "pending"):
        assert ("DELETE", name) not in ev and ("CREATE", name) not in ev, ev
        assert ("MOVED_TO", name) in ev, ev
    assert (v.link("current"), v.link("previous")) == ("b", "a")


def test_rollback_switches_current_by_rename(v):
    v.slot("a")
    v.slot("b")
    os.symlink("b", str(v.root / "current"))
    os.symlink("a", str(v.root / "previous"))
    (v.root / "pending").write_bytes(b"b\n")
    ev = _events(v.root, lambda: v.run("rollback"))
    assert ("DELETE", "current") not in ev and ("CREATE", "current") not in ev and ("MOVED_TO", "current") in ev, ev
    assert v.link("current") == "a"


def test_confirm_removes_pending_and_trial(v):
    v.slot("a")
    assert v.run("activate", "a", FP, NOW).returncode == 0
    (v.root / "trial").write_bytes(b"")
    p = v.run("confirm")
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    assert not (v.root / "pending").exists() and not (v.root / "trial").exists()
    assert v.link("current") == "a"


def test_confirm_with_nothing_pending_is_refused(v):
    refused(v.run("confirm"))


def test_rollback_points_current_at_previous_and_removes_pending_and_trial(v):
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    assert v.run("activate", "b", FP, NOW).returncode == 0
    (v.root / "trial").write_bytes(b"")
    p = v.run("rollback")
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    assert (v.link("current"), v.link("previous")) == ("a", "a")
    assert not (v.root / "pending").exists() and not (v.root / "trial").exists()


def test_rollback_with_no_previous_removes_current(v):
    v.slot("a")
    assert v.run("activate", "a", FP, NOW).returncode == 0
    assert v.run("rollback").returncode == 0
    assert v.link("current") is None and not (v.root / "pending").exists()


def test_rollback_refuses_a_previous_naming_no_slot(v):
    v.slot("a")
    os.symlink("a", str(v.root / "current"))
    os.symlink("zz", str(v.root / "previous"))
    (v.root / "pending").write_bytes(b"a\n")
    refused(v.run("rollback"))
    assert v.link("current") == "a"


def test_the_source_reads_no_pem_and_names_boringssls_calls():
    text = SOURCE.read_text(encoding="utf-8")
    assert "ED25519_verify(" in text and "SHA256(" in text
    assert "PEM_" not in text and "EVP_" not in text
    assert "/data/vendor/sdv-ota" in text and "/vendor/etc/sdv-ota" in text
    assert "test-ed25519.der" in text and "release-ed25519.der" in text
    assert "rename" in text


# --- the launcher -------------------------------------------------------------------------------------------------------

STUB_LOG = r"""#!/bin/sh
echo "log $*" >> "$STUB_CALLS"
"""
STUB_GETPROP = r"""#!/bin/sh
echo "getprop $*" >> "$STUB_CALLS"
case $1 in
ro.build.fingerprint) echo "$STUB_FP" ;;
esac
"""
STUB_SETPROP = r"""#!/bin/sh
echo "setprop $*" >> "$STUB_CALLS"
"""
STUB_VERIFY = r"""#!/bin/sh
echo "verify-stub $*" >> "$STUB_CALLS"
R=$SDV_OTA_ROOT
case $1 in
verify)
    case " $STUB_GOOD " in *" $2 "*) exit 0 ;; esac
    echo "sdv-ota-verify: refused" >&2
    exit 1 ;;
rollback)
    [ -z "$STUB_ROLLBACK_FAILS" ] || exit 1
    P=$(cat "$R/pending" 2>/dev/null)
    if [ -n "$P" ] && [ "$P" = "$(readlink "$R/current" 2>/dev/null)" ]; then
        V=$(readlink "$R/previous" 2>/dev/null)
        if [ -n "$V" ] && [ "$V" != "$P" ]; then ln -sfn "$V" "$R/current"; else rm -f "$R/current"; fi
    fi
    rm -f "$R/trial" "$R/pending"
    exit 0 ;;
esac
exit 2
"""


class Launch:
    """The launcher's stand-in device: a slot root, stub getprop/setprop/log on PATH, a stub verifier, a vendor copy."""

    def __init__(self, tmp: Path, shell: str = "sh") -> None:
        self.tmp = tmp
        self.shell = shell
        self.root = tmp / "sdv-ota"
        self.root.mkdir()
        self.bin = tmp / "bin"
        self.bin.mkdir()
        self.calls = tmp / "calls.log"
        self.calls.write_bytes(b"")
        for name, body in (("log", STUB_LOG), ("getprop", STUB_GETPROP), ("setprop", STUB_SETPROP)):
            self._script(self.bin / name, body)
        self.verify = tmp / "sdv-ota-verify"
        self._script(self.verify, STUB_VERIFY)
        self.vendor = tmp / "car_units_persist.sh"
        self.vendor.write_bytes(b'echo "ran vendor $*" >> "$STUB_CALLS"\n')

    @staticmethod
    def _script(p: Path, body: str) -> None:
        p.write_bytes(body.encode("ascii"))
        os.chmod(str(p), 0o755)

    def slot(self, s: str) -> None:
        d = self.root / s
        d.mkdir()
        (d / "payload.lst").write_bytes(("sdv-pi5-payload/1\nfingerprint %s\nfile %s go.sh\nrun go.sh\n"
                                         % (PREFIX, "0" * 64)).encode("ascii"))
        (d / "go.sh").write_bytes(('echo "ran slot %s" >> "$STUB_CALLS"\n' % s).encode("ascii"))

    def link(self, name: str, target: str) -> None:
        os.symlink(target, str(self.root / name))

    def run(self, good: str = "a b", rollback_fails: bool = False) -> List[str]:
        env = {"PATH": "%s:%s" % (self.bin, os.environ.get("PATH", "/usr/bin:/bin")), "STUB_CALLS": str(self.calls),
               "STUB_FP": FP, "STUB_GOOD": good, "SDV_OTA_ROOT": str(self.root), "SDV_OTA_VERIFY": str(self.verify),
               "SDV_OTA_VENDOR_COPY": str(self.vendor), "SDV_OTA_SH": "sh", "STUB_ROLLBACK_FAILS": "1" if rollback_fails else ""}
        done = subprocess.run([self.shell, str(LAUNCHER)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        assert done.returncode == 0, done.stdout
        return self.calls.read_text(encoding="ascii").splitlines()


@pytest.fixture(params=["dash", "bash", "mksh"])
def ln(tmp_path: Path, request: Any) -> Launch:
    if os.name != "posix":
        pytest.skip("the launcher runs under a POSIX sh (WSL)")
    if shutil.which(request.param) is None:
        pytest.skip(request.param + " is not on PATH")
    return Launch(tmp_path, request.param)


def _ran(calls: List[str]) -> List[str]:
    return [c for c in calls if c.startswith("ran ")]


@posix_only
def test_the_launcher_runs_current_when_it_verifies(ln):
    ln.slot("a")
    ln.slot("b")
    ln.link("current", "a")
    ln.link("previous", "b")
    calls = ln.run()
    assert _ran(calls) == ["ran slot a"]
    assert "verify-stub verify a " + FP in calls
    assert not [c for c in calls if "rollback" in c]


@posix_only
def test_a_pending_slot_alone_gets_its_trial(ln):
    ln.slot("a")
    ln.link("current", "a")
    (ln.root / "pending").write_bytes(b"a\n")
    calls = ln.run()
    assert (ln.root / "trial").exists() and (ln.root / "pending").exists()
    assert _ran(calls) == ["ran slot a"]
    assert not [c for c in calls if "rollback" in c]


@posix_only
def test_with_no_pending_slot_no_trial_is_written(ln):
    """a stray trial would make the next activate's first start a rollback with no trial run."""
    ln.slot("a")
    ln.link("current", "a")
    calls = ln.run()
    assert _ran(calls) == ["ran slot a"]
    assert not (ln.root / "trial").exists() and not (ln.root / "pending").exists()
    assert not [c for c in calls if "rollback" in c]


@posix_only
def test_a_trial_never_confirmed_is_rolled_back_at_the_next_start(ln):
    ln.slot("a")
    ln.slot("b")
    ln.link("current", "b")
    ln.link("previous", "a")
    (ln.root / "pending").write_bytes(b"b\n")
    (ln.root / "trial").write_bytes(b"")
    calls = ln.run()
    first_verify = next(i for i, c in enumerate(calls) if c.startswith("verify-stub verify "))
    assert calls.index("verify-stub rollback") < first_verify
    assert _ran(calls) == ["ran slot a"]
    assert not (ln.root / "pending").exists() and not (ln.root / "trial").exists()
    assert os.readlink(str(ln.root / "current")) == "a"


@posix_only
@pytest.mark.parametrize("current,previous,pending,ran", [
    ("b", "a", b"b\n", "slot a"),            # the verifier refused before it moved current
    ("b", "x", b"b\n", "vendor "),           # previous names no slot
    ("b", None, b"b\n", "vendor "),
    ("b", "a", b"zz\n", "slot a"),           # pending names no slot: the current slot is the one doubted
    ("a", "b", b"b\n", "slot a"),            # current was moved, or never switched: the confirmed slot runs
])
def test_a_failed_rollback_never_runs_the_unconfirmed_slot(ln, current, previous, pending, ran):
    ln.slot("a")
    ln.slot("b")
    ln.link("current", current)
    if previous is not None:
        ln.link("previous", previous)
    (ln.root / "pending").write_bytes(pending)
    (ln.root / "trial").write_bytes(b"")
    calls = ln.run(rollback_fails=True)
    assert "verify-stub rollback" in calls and _ran(calls) == ["ran " + ran]


@posix_only
@pytest.mark.parametrize("previous,pending,ran", [
    ("a", b"b\n", "slot a"),
    (None, b"b\n", "vendor "),
    ("a", b"zz\n", "slot a"),                # pending names no slot: the current slot is the one doubted
])
def test_a_pending_slot_whose_trial_cannot_be_marked_is_not_run_and_the_launcher_goes_on(ln, previous, pending, ran):
    """With no mark every start would be the first trial again, for ever, and the slot would never be rolled back. A link to
    nowhere in trial's place cannot be written by any user, root included. A failed redirection of `:` ends dash and mksh."""
    ln.slot("a")
    ln.slot("b")
    ln.link("current", "b")
    if previous is not None:
        ln.link("previous", previous)
    (ln.root / "pending").write_bytes(pending)
    os.symlink("/nowhere/at/all", str(ln.root / "trial"))
    for _ in range(2):
        ln.calls.write_bytes(b"")
        calls = ln.run()
        assert _ran(calls) == ["ran " + ran]
        assert "log -t sdv_ota_launch trial could not be written: slot b is not run" in calls
        assert calls[-2] == "setprop %s %s" % (SLOT_PROP, "a" if ran == "slot a" else "vendor")
    assert (ln.root / "pending").read_bytes() == pending and os.readlink(str(ln.root / "current")) == "b"


@posix_only
def test_current_failing_verify_falls_back_to_previous(ln):
    ln.slot("a")
    ln.slot("b")
    ln.link("current", "b")
    ln.link("previous", "a")
    calls = ln.run(good="a")
    assert _ran(calls) == ["ran slot a"]
    assert "verify-stub verify b " + FP in calls and "verify-stub verify a " + FP in calls


@posix_only
def test_with_neither_slot_good_the_vendor_copy_runs_and_previous_is_never_run_unverified(ln):
    ln.slot("a")
    ln.slot("b")
    ln.link("current", "b")
    ln.link("previous", "a")
    calls = ln.run(good="")
    assert _ran(calls) == ["ran vendor "]
    assert "verify-stub verify a " + FP in calls


@posix_only
def test_with_no_slot_the_vendor_copy_runs(ln):
    calls = ln.run()
    assert _ran(calls) == ["ran vendor "]
    assert not [c for c in calls if c.startswith("verify-stub verify ")]


@posix_only
@pytest.mark.parametrize("setup,ran", [("current", "a"), ("previous", "a"), ("vendor", "vendor")])
def test_the_ran_slot_property_names_the_slot_execd_and_is_set_before_exec(ln, setup, ran):
    """the marker and vendor.sdv.ota_slot reset at the top, then the slot (or `vendor`) before exec."""
    ln.slot("a")
    ln.slot("b")
    if setup == "current":
        ln.link("current", "a")
    elif setup == "previous":
        ln.link("current", "b")
        ln.link("previous", "a")
    calls = ln.run(good="a")
    named = "setprop %s %s" % (SLOT_PROP, ran)
    assert [c for c in calls if c.startswith("setprop ")] == ["setprop %s 0" % MARKER, "setprop %s none" % SLOT_PROP, named]
    assert calls.index(named) < calls.index(_ran(calls)[0])


STUB_SETPROP_TRIAL = r"""#!/bin/sh
echo "setprop $*" >> "$STUB_CALLS"
if [ -e "$SDV_OTA_ROOT/trial" ]; then echo "trial-present" >> "$STUB_CALLS"; fi
"""


@posix_only
def test_the_marker_and_the_ran_slot_are_reset_before_trial_is_written(ln):
    """an order assertion on purpose: with `pending` alone this start writes `trial`; both resets
    come while no `trial` exists, so a trial, marker 1 and the pushed slot can come only from a payload this start
    exec'd. The setprop stub notes each call made while `trial` exists."""
    Launch._script(ln.bin / "setprop", STUB_SETPROP_TRIAL)
    ln.slot("a")
    ln.link("current", "a")
    (ln.root / "pending").write_bytes(b"a\n")
    calls = ln.run()
    resets = ["setprop %s 0" % MARKER, "setprop %s none" % SLOT_PROP]
    assert [c for c in calls if c.startswith("setprop ")] == resets + ["setprop %s a" % SLOT_PROP]
    assert "trial-present" in calls and (ln.root / "trial").exists()
    assert all(calls.index(r) < calls.index("trial-present") for r in resets), calls


@posix_only
def test_the_launcher_logs_which_one_it_runs_under_its_tag(ln):
    ln.slot("a")
    ln.link("current", "a")
    calls = ln.run()
    assert [c for c in calls if c.startswith("log ")][-1] == "log -t sdv_ota_launch running current (slot a)"
    second = ln.tmp / "second"
    second.mkdir()
    calls2 = Launch(second).run()
    assert [c for c in calls2 if c.startswith("log ")][-1] == "log -t sdv_ota_launch running the vendor copy"


@posix_only
def test_a_link_naming_no_slot_is_passed_over(ln):
    ln.slot("a")
    ln.link("current", "../x")
    ln.link("previous", "a")
    calls = ln.run()
    assert _ran(calls) == ["ran slot a"]
    assert not [c for c in calls if "../x" in c and c.startswith("verify-stub")]


def test_the_launcher_names_its_paths_and_reads_the_fingerprint_from_getprop():
    text = LAUNCHER.read_text(encoding="utf-8")
    assert "/data/vendor/sdv-ota" in text and "/vendor/bin/sdv-ota-verify" in text and "/vendor/bin/car_units_persist.sh" in text
    assert "getprop ro.build.fingerprint" in text
    assert "TAG=sdv_ota_launch" in text
    assert "bash" not in text.split("\n", 1)[0]


def test_the_rc_runs_the_launcher_as_root_on_boot_completed():
    text = RC.read_text(encoding="utf-8")
    assert "service vendor.sdv_ota_launch /system/bin/sh /vendor/bin/sdv-ota-launch.sh\n" in text
    for line in ("    user root\n", "    disabled\n", "    oneshot\n", "    seclabel u:r:shell:s0\n",
                 "on property:sys.boot_completed=1\n    start vendor.sdv_ota_launch\n"):
        assert line in text
    assert "mkdir /data/vendor/sdv-ota 0700 root root" in text
    assert "service car_units_persist" not in text


def test_android_bp_builds_a_vendor_binary_against_boringssls_shared_libcrypto():
    text = BP.read_text(encoding="utf-8")
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    blocks = code.split("\n}\n")
    # Exactly two modules, of these types: no third module and no second block of the same name.
    assert [block.split("{", 1)[0].strip() for block in blocks if block.strip()] == ["cc_binary", "sh_binary"], code
    assert len(re.findall(r"(?m)^\w+ \{$", code)) == 2, code

    # Each block's whole property list, sorted, so no further property (stem, enabled, ldflags, sub_dir...) slips in
    # and a duplicated line fails too.
    def props(block: str) -> list[str]:
        return sorted(line.strip() for line in block.split("{", 1)[1].splitlines() if line.strip() not in ("", "}"))

    verify = next(block for block in blocks if 'name: "sdv-ota-verify"' in block)
    assert verify.lstrip().startswith("cc_binary {"), verify
    assert props(verify) == sorted([
        'name: "sdv-ota-verify",', "vendor: true,", 'srcs: ["sdv_ota_verify.c"],', 'shared_libs: ["libcrypto"],',
        'cflags: ["-Wall", "-Wextra", "-Werror"],', 'init_rc: ["init.sdv_ota_launch.rc"],']), verify
    launch = next(block for block in blocks if 'name: "sdv-ota-launch.sh"' in block)
    assert launch.lstrip().startswith("sh_binary {"), launch
    assert props(launch) == sorted([
        'name: "sdv-ota-launch.sh",', "vendor: true,", 'src: "sdv-ota-launch.sh",']), launch
    # libcrypto_static's visibility leaves out device/brcm/rpi5 (android-17.0.0_r1), so the
    # comment may name it but no module may use it.
    for absent in ("static_executable", "static_libs", "libcrypto_static", '"-static"'):
        assert absent not in code, absent
    # The comment's reason rests on that visibility alone: it claims no missing vendor variant of libcrypto_static.
    comment = " ".join(" ".join(line.lstrip()[2:] for line in text.splitlines() if line.lstrip().startswith("//")).split())
    assert ("libcrypto_static is a cc_library_static whose visibility list leaves out //device/brcm/rpi5 (it names "
            "//vendor:__subpackages__), so a cc_binary here cannot depend on it;") in comment
    for absent in ("no vendor_available", "vendor variant of it"):
        assert absent not in comment, absent
    readme = " ".join((OTA_DIR / "README.md").read_text(encoding="utf-8").split())
    assert "as a vendor binary linking BoringSSL's shared `libcrypto`" in readme
    assert ("with that library on the same read-only vendor partition"
            in readme)
    assert "static vendor binary" not in readme
    assert "static vendor binary" not in SOURCE.read_text(encoding="utf-8")
    # No word that begins with "static" in the README's verifier item or in the source's header comment.
    item = readme.split("**The verifier**", 1)[1].split("usage is exit 2.", 1)[0]
    assert re.search(r"\bstatic", item, re.IGNORECASE) is None, item
    header = " ".join(SOURCE.read_text(encoding="utf-8").split("*/", 1)[0].replace(" * ", " ").split())
    assert re.search(r"\bstatic", header, re.IGNORECASE) is None, header
    # No "static(ally) linked/vendor/executable/binary" in the README item, the source header or Android.bp's comment.
    for words in (item, header, comment):
        assert re.search(r"\bstatic(ally)?\b (linked|vendor|executable|binary)", words, re.IGNORECASE) is None, words


@pytest.mark.parametrize("path", [SOURCE, LAUNCHER, RC, BP, SHIM])
def test_the_files_are_ascii_with_lf_only(path):
    data = path.read_bytes()
    assert b"\r" not in data and data.endswith(b"\n")
    data.decode("ascii")


# --- the slot switch under a stop: activate's order, confirm's and rollback's -------------------------------------------

TRACE_C = r"""
#define _GNU_SOURCE
#include <dlfcn.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>

/* TEST ONLY, built in pytest's tmp dir: logs the verifier's renameat, unlinkat and fsync to $SDV_TRACE, and _exit(137)
 * right after the rename or unlink of the name $SDV_STOP_AFTER: a stop (a kill or a power cut) at that point. */
static void note(const char *what, const char *name)
{
    const char *path = getenv("SDV_TRACE");
    if (path == NULL)
        return;
    int fd = open(path, O_WRONLY | O_APPEND | O_CREAT, 0600);
    if (fd < 0)
        return;
    char line[256];
    int n = snprintf(line, sizeof line, "%s %s\n", what, name);
    if (n > 0 && write(fd, line, (size_t)n) < 0)
        n = 0;
    close(fd);
}

static void stop_after(const char *name)
{
    const char *stop = getenv("SDV_STOP_AFTER");
    if (stop != NULL && strcmp(stop, name) == 0)
        _exit(137);
}

int renameat(int ofd, const char *old, int nfd, const char *new)
{
    int (*real)(int, const char *, int, const char *) = (int (*)(int, const char *, int, const char *))dlsym(RTLD_NEXT, "renameat");
    int r = real(ofd, old, nfd, new);
    if (r == 0) {
        note("rename", new);
        stop_after(new);
    }
    return r;
}

int unlinkat(int fd, const char *name, int flags)
{
    int (*real)(int, const char *, int) = (int (*)(int, const char *, int))dlsym(RTLD_NEXT, "unlinkat");
    int r = real(fd, name, flags);
    if (r == 0) {
        note("unlink", name);
        stop_after(name);
    }
    return r;
}

int fsync(int fd)
{
    int (*real)(int) = (int (*)(int))dlsym(RTLD_NEXT, "fsync");
    struct stat st;
    int r = real(fd);
    if (r == 0 && fstat(fd, &st) == 0)
        note("fsync", S_ISDIR(st.st_mode) ? "dir" : "file");
    return r;
}
"""


@pytest.fixture(scope="module")
def tracer(built: Verifier) -> Path:
    src = built.tmp / "trace.c"
    src.write_bytes(TRACE_C.encode("ascii"))
    so = built.tmp / "trace.so"
    done = subprocess.run(["gcc", "-shared", "-fPIC", "-O1", "-o", str(so), str(src), "-ldl"], stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, timeout=300)
    assert done.returncode == 0, done.stdout.decode("utf-8", "replace")
    return so


def _traced(v: Verifier, so: Path, *args: str, stop_after: Optional[str] = None) -> Tuple[int, List[str]]:
    """Run the verifier under the trace: (its exit status, the steps: `rename X`, `unlink X` for names without a
    leading dot, `fsync dir`)."""
    log = v.tmp / "trace.log"
    if log.exists():
        log.unlink()
    env = dict(os.environ, LD_PRELOAD=str(so), SDV_TRACE=str(log))
    if stop_after is not None:
        env["SDV_STOP_AFTER"] = stop_after
    p = v.run(*args, env=env)
    lines = log.read_text(encoding="ascii").splitlines() if log.exists() else []
    steps = [ln for ln in lines if ln == "fsync dir" or (ln.split(" ", 1)[0] in ("rename", "unlink")
                                                         and not ln.split(" ", 1)[1].startswith("."))]
    return p.returncode, steps


def test_activate_removes_trial_then_switches_previous_then_writes_pending_then_current_each_synced(v, tracer):
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    os.symlink("b", str(v.root / "previous"))           # stale: it names the slot being activated
    (v.root / "trial").write_bytes(b"")                 # stale: nothing is pending
    rc, steps = _traced(v, tracer, "activate", "b", FP, NOW)
    assert rc == 0
    assert steps == ["unlink trial", "rename previous", "fsync dir", "rename pending", "fsync dir", "rename current",
                     "fsync dir"]
    assert (v.link("current"), v.link("previous")) == ("b", "a")
    assert (v.root / "pending").read_bytes() == b"b\n" and not (v.root / "trial").exists()


def test_confirm_raises_the_record_then_removes_trial_then_pending_each_synced(v, tracer):
    v.slot("a")
    assert v.run("activate", "a", FP, NOW).returncode == 0
    (v.root / "trial").write_bytes(b"")
    rc, steps = _traced(v, tracer, "confirm")
    assert rc == 0
    assert steps == ["rename accepted", "fsync dir", "unlink trial", "fsync dir", "unlink pending", "fsync dir"]


def test_rollback_moves_current_then_removes_trial_then_pending_each_synced(v, tracer):
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    assert v.run("activate", "b", FP, NOW).returncode == 0
    (v.root / "trial").write_bytes(b"")
    rc, steps = _traced(v, tracer, "rollback")
    assert rc == 0
    assert steps == ["rename current", "fsync dir", "unlink trial", "fsync dir", "unlink pending", "fsync dir"]
    assert v.link("current") == "a"


def test_rollback_leaves_a_current_that_does_not_name_the_pending_slot(v):
    """activate stopped after `pending` (current a confirmed, previous b, pending b): rollback keeps a."""
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    os.symlink("b", str(v.root / "previous"))
    (v.root / "pending").write_bytes(b"b\n")
    (v.root / "trial").write_bytes(b"")
    p = v.run("rollback")
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    assert (v.link("current"), v.link("previous")) == ("a", "b")
    assert not (v.root / "pending").exists() and not (v.root / "trial").exists()


def test_rollback_with_nothing_pending_moves_nothing_and_removes_a_stray_trial(v):
    v.slot("a")
    v.slot("b")
    os.symlink("b", str(v.root / "current"))
    os.symlink("a", str(v.root / "previous"))
    (v.root / "trial").write_bytes(b"")
    assert v.run("rollback").returncode == 0
    assert (v.link("current"), v.link("previous")) == ("b", "a") and not (v.root / "trial").exists()


def test_rollback_with_previous_naming_the_pending_slot_removes_current(v):
    v.slot("b")
    os.symlink("b", str(v.root / "current"))
    os.symlink("b", str(v.root / "previous"))
    (v.root / "pending").write_bytes(b"b\n")
    assert v.run("rollback").returncode == 0
    assert v.link("current") is None and not (v.root / "pending").exists()


@pytest.mark.parametrize("body", [b"c\n", b"a", b"ab\n", b"", b"a ", b"ax"])
def test_a_pending_of_another_form_is_refused(v, body):
    """`a ` and `ax`: two bytes whose second is no LF (the slot file's form)."""
    v.slot("a")
    os.symlink("a", str(v.root / "current"))
    (v.root / "pending").write_bytes(body)
    refused(v.run("rollback"))
    assert v.link("current") == "a" and (v.root / "pending").read_bytes() == body


def test_a_current_link_of_two_characters_is_refused_by_activate(v):
    """`ab` is no slot, though its first character is one."""
    v.slot("b")
    os.symlink("ab", str(v.root / "current"))
    before = sorted(os.listdir(str(v.root)))
    assert "names no slot" in refused(v.run("activate", "b", FP, NOW))
    assert sorted(os.listdir(str(v.root))) == before and os.readlink(str(v.root / "current")) == "ab"


def test_activate_with_a_pending_trial_changes_nothing(v):
    """activate refuses while `pending` exists."""
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    (v.root / "pending").write_bytes(b"a\n")
    (v.root / "trial").write_bytes(b"")
    before = sorted(os.listdir(str(v.root)))
    assert "pending" in refused(v.run("activate", "b", FP, NOW))
    assert sorted(os.listdir(str(v.root))) == before
    assert v.link("current") == "a" and v.link("previous") is None and (v.root / "pending").read_bytes() == b"a\n"


def test_activate_removes_a_stale_trial(v):
    """a `trial` with nothing pending is stale; left there, the new slot's first start would roll it back."""
    v.slot("a")
    v.slot("b")
    os.symlink("a", str(v.root / "current"))
    (v.root / "trial").write_bytes(b"")
    assert v.run("activate", "b", FP, NOW).returncode == 0
    assert not (v.root / "trial").exists() and (v.root / "pending").read_bytes() == b"b\n"


def test_activate_with_no_current_removes_a_previous_naming_the_slot_and_keeps_one_naming_the_other(v):
    v.slot("a")
    os.symlink("a", str(v.root / "previous"))
    assert v.run("activate", "a", FP, NOW).returncode == 0
    assert (v.link("current"), v.link("previous")) == ("a", None)
    v.reset()
    v.slot("a")
    v.slot("b")
    os.symlink("b", str(v.root / "previous"))
    assert v.run("activate", "a", FP, NOW).returncode == 0
    assert (v.link("current"), v.link("previous")) == ("a", "b")


@pytest.mark.parametrize("trial", [False, True])
def test_confirm_refuses_a_pending_slot_that_is_not_current(v, trial):
    """Both slots are there and verify, so nothing but the rule refuses: the slot confirmed is the one that runs."""
    v.slot("a")
    v.slot("b")
    os.symlink("b", str(v.root / "current"))
    (v.root / "pending").write_bytes(b"a\n")
    if trial:
        (v.root / "trial").write_bytes(b"")
    assert refused(v.run("confirm")).endswith("the pending slot is not the current slot")
    assert (v.root / "pending").read_bytes() == b"a\n" and (v.root / "trial").exists() == trial
    assert not (v.root / "accepted").exists() and v.link("current") == "b"


def _real_starts(v: Verifier, n: int) -> List[str]:
    """`n` starts of the real launcher on the real verifier's slot root, with stub getprop, setprop and log: what ran."""
    stubs = v.tmp / "launch-stubs"
    if not stubs.exists():
        stubs.mkdir()
        for name, body in (("log", STUB_LOG), ("getprop", STUB_GETPROP), ("setprop", STUB_SETPROP)):
            Launch._script(stubs / name, body)
        (stubs / "vendor-copy.sh").write_bytes(b'echo "ran vendor" >> "$STUB_CALLS"\n')
    calls = v.tmp / "launch-calls.log"
    calls.write_bytes(b"")
    env = {"PATH": "%s:%s" % (stubs, os.environ.get("PATH", "/usr/bin:/bin")), "STUB_CALLS": str(calls), "STUB_FP": FP,
           "SDV_OTA_ROOT": str(v.root), "SDV_OTA_VERIFY": str(v.bin), "SDV_OTA_VENDOR_COPY": str(stubs / "vendor-copy.sh"),
           "SDV_OTA_SH": "sh"}
    for _ in range(n):
        done = subprocess.run(["sh", str(LAUNCHER)], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        assert done.returncode == 0, done.stdout
    return [c for c in calls.read_text(encoding="ascii").splitlines() if c.startswith("ran ")]


def _runs(slot: str) -> Tuple[Tuple[str, bytes], ...]:
    return (("run.sh", ('echo "ran slot %s" >> "$STUB_CALLS"\n' % slot).encode("ascii")),)


@posix_only
@pytest.mark.parametrize("previous", [None, "b"], ids=["no-previous", "stale-previous"])
@pytest.mark.parametrize("stop,ran", [
    ("trial", ["ran slot a", "ran slot a"]),
    ("previous", ["ran slot a", "ran slot a"]),
    ("pending", ["ran slot a", "ran slot a"]),
    ("current", ["ran slot b", "ran slot a"]),
])
def test_a_stop_inside_activate_never_loses_the_confirmed_slot(v, tracer, previous, stop, ran):
    """a power cut on the Pi 5: slot a confirmed and current, slot b pushed; activate b stops right
    after one of its steps; then two real starts of the launcher on the real verifier. The confirmed slot a runs at the
    last start and is current; nothing is left pending; b, never confirmed, runs at most as its one trial."""
    v.slot("a", files=_runs("a"))
    v.slot("b", files=_runs("b"))
    os.symlink("a", str(v.root / "current"))
    if previous:
        os.symlink(previous, str(v.root / "previous"))
    (v.root / "trial").write_bytes(b"")                 # stale: so `trial` is a step too
    rc, _steps = _traced(v, tracer, "activate", "b", FP, NOW, stop_after=stop)
    assert rc == 137
    assert _real_starts(v, 2) == ran
    assert v.link("current") == "a"
    assert not (v.root / "pending").exists() and not (v.root / "trial").exists()


# --- the order and the expiry -------------------------------------------------------------------------------------------

SEQ = 7


def _line(d: Path, kind: str = "test") -> str:
    data = (d / "statement.json").read_bytes()
    return "%s %d %s\n" % (kind, json.loads(data)["sequence"], _sha(data))


def _accept(v: Verifier, slot: str, **over: Any) -> str:
    """`slot` written, activated and confirmed, as a push does: the record's line of it."""
    d = v.slot(slot, **over)
    assert v.run("activate", slot, FP, NOW).returncode == 0 and v.run("confirm").returncode == 0
    return _line(d, "test" if over.get("test", True) else "release")


def _refused_and_unchanged(v: Verifier, slot: str, now: str = NOW) -> str:
    before = {n: (v.root / n).read_bytes() for n in os.listdir(str(v.root)) if (v.root / n).is_file()}, v.link("current")
    why = refused(v.run("activate", slot, FP, now))
    assert before == ({n: (v.root / n).read_bytes() for n in os.listdir(str(v.root)) if (v.root / n).is_file()}, v.link("current"))
    return why


def test_accepted_prints_nothing_on_a_first_run_and_the_record_after_a_confirm(v):
    p = v.run("accepted")
    assert (p.returncode, p.stdout, p.stderr) == (0, "", "")
    v.slot("a", sequence=SEQ)
    assert v.run("activate", "a", FP, NOW).returncode == 0
    assert v.run("accepted").stdout == ""                       # a trial is not accepted yet
    assert v.run("confirm").returncode == 0
    assert v.run("accepted").stdout == _line(v.root / "a") == (v.root / "accepted").read_text(encoding="ascii")
    assert (v.root / "accepted").stat().st_mode & 0o777 == 0o600


def test_a_rolled_back_trial_leaves_the_record(v):
    line = _accept(v, "a", sequence=SEQ)
    v.slot("b", sequence=SEQ + 5)
    assert v.run("activate", "b", FP, NOW).returncode == 0 and v.run("rollback").returncode == 0
    assert v.run("accepted").stdout == line


def test_activate_refuses_an_older_statement_and_another_one_of_the_same_sequence(v):
    _accept(v, "a", sequence=SEQ)
    v.slot("b", sequence=SEQ - 1)
    assert "below the highest accepted" in _refused_and_unchanged(v, "b")
    shutil.rmtree(str(v.root / "b"))
    v.slot("b", sequence=SEQ, version="1.3.1")
    assert "accepted for another statement" in _refused_and_unchanged(v, "b")


@pytest.mark.parametrize("sequence", [SEQ, SEQ + 1, 2 ** 53 - 1])
def test_the_same_statement_and_a_newer_one_are_accepted(v, sequence):
    _accept(v, "a", sequence=SEQ)
    assert v.run("accepted").stdout != "" and _accept(v, "b", sequence=sequence) == v.run("accepted").stdout


def test_each_kind_has_its_own_record_and_the_release_line_comes_first(v):
    t = _accept(v, "a", sequence=SEQ)
    r = _accept(v, "b", sequence=2, test=False)
    assert v.run("accepted").stdout == r + t


@pytest.mark.parametrize("not_after,ok", [("2099-01-02T03:04:06Z", True), (NOW, False), ("2099-01-02T03:04:04Z", False),
                                          ("2098-12-31T23:59:59Z", False)])
def test_activate_judges_not_after_by_the_time_it_is_given(v, not_after, ok):
    v.slot("a", not_after=not_after)
    if ok:
        assert v.run("activate", "a", FP, NOW).returncode == 0
    else:
        assert "not_after has passed" in _refused_and_unchanged(v, "a")


@pytest.mark.parametrize("over,why", [({"sequence": 0}, "sequence"), ({"sequence": -3}, "sequence"), ({"sequence": "7"}, "sequence"),
                                      ({"sequence": 10 ** 16}, "sequence"), ({"not_after": "2099-12-31"}, "not_after"),
                                      ({"not_after": None}, "not_after"), ({"not_after": "2099-12-31T00:00:00+"}, "not_after")])
def test_a_signed_statement_without_a_sequence_or_not_after_in_its_form_is_not_activated(v, over, why):
    v.slot("a", **over)
    assert v.run("verify", "a", FP).returncode == 0
    assert "holds no %s in its form" % why in _refused_and_unchanged(v, "a")


@pytest.mark.parametrize("now", ["", "0", "2099-01-02", "2099-01-02T03:04:05", "2099-01-02T03:04:05z", "2099-01-02 03:04:05Z",
                                 NOW + "Z", "209x-01-02T03:04:05Z"])
def test_a_time_of_another_form_is_a_usage_error(v, now):
    v.slot("a")
    assert v.run("activate", "a", FP, now).returncode == 2
    assert v.run("activate", "a", FP).returncode == 2
    assert v.link("current") is None


def test_verify_holds_a_slot_to_neither_the_record_nor_a_time(v):
    """the launcher's check at every start: a lapsed payload goes on running, and an older `previous` stays a way back."""
    _accept(v, "a", sequence=SEQ)
    v.slot("b", sequence=1, not_after="2001-01-01T00:00:00Z")
    assert v.run("verify", "b", FP).returncode == 0


@pytest.mark.parametrize("body", [b"", b"\n", b"test 7 " + b"d" * 64, b"test 0 " + b"d" * 64 + b"\n", b"test 07 " + b"d" * 64 + b"\n",
                                  b"test 7 " + b"D" * 64 + b"\n", b"test 7 " + b"d" * 63 + b"\n", b"test  7 " + b"d" * 64 + b"\n",
                                  b"test 12345678901234567 " + b"d" * 64 + b"\n", b"tes", b"test ", b"test 7", b"x" * 300,
                                  b"test 1 " + b"d" * 64 + b"\nrelease 1 " + b"d" * 64 + b"\n",
                                  (b"test 1 " + b"d" * 64 + b"\n") * 2, b"other 1 " + b"d" * 64 + b"\n",
                                  b"test  " + b"d" * 64 + b"\n", b"test 3\n" + b"d" * 64 + b"\n"], ids=str)
def test_a_record_of_another_form_refuses_and_is_never_read_as_none(v, body):
    v.slot("a", sequence=SEQ)
    (v.root / "accepted").write_bytes(body)
    assert "accepted" in _refused_and_unchanged(v, "a")
    refused(v.run("accepted"))
    os.symlink("a", str(v.root / "current"))
    (v.root / "pending").write_bytes(b"a\n")
    refused(v.run("confirm"))
    assert (v.root / "pending").exists() and (v.root / "accepted").read_bytes() == body


def test_a_record_that_is_a_link_is_refused(v):
    v.slot("a")
    os.symlink("elsewhere", str(v.root / "accepted"))
    refused(v.run("activate", "a", FP, NOW))
    refused(v.run("accepted"))


def test_confirm_reads_the_statement_only_under_its_signature(v):
    """the slot changed while its trial ran: the record is not raised to a sequence nobody signed."""
    d = v.slot("a", sequence=SEQ)
    assert v.run("activate", "a", FP, NOW).returncode == 0
    data = (d / "statement.json").read_bytes()
    (d / "statement.json").write_bytes(data.replace(b'"sequence":7', b'"sequence":9'))
    assert "signature" in refused(v.run("confirm"))
    assert not (v.root / "accepted").exists() and (v.root / "pending").exists()


@posix_only
@pytest.mark.parametrize("stop,current,confirmed", [(".accepted.tmp", "a", False), ("accepted", "a", False), ("trial", "b", True),
                                                    ("pending", "b", True)])
def test_a_stop_inside_confirm_never_leaves_an_older_statement_open(v, tracer, stop, current, confirmed):
    """a power cut on the Pi 5 between the accept and its end. Before the record is raised or right after it, the next start
    rolls the trial back to a; the raised record stays, the same statement goes in again and an older one does not."""
    old = _accept(v, "a", files=_runs("a"), sequence=SEQ)
    d = v.slot("b", files=_runs("b"), sequence=SEQ + 1)
    assert v.run("activate", "b", FP, NOW).returncode == 0
    assert _real_starts(v, 1) == ["ran slot b"]
    if stop == ".accepted.tmp":
        (v.root / stop).write_bytes(b"left by an earlier stop")
    rc, _steps = _traced(v, tracer, "confirm", stop_after=stop)
    assert rc == 137
    assert v.run("accepted").stdout == (old if stop == ".accepted.tmp" else _line(d))
    if stop == "trial":                                         # pending alone: the next start is a trial again
        assert v.run("confirm").returncode == 0
    assert _real_starts(v, 2)[-1] == "ran slot " + current and v.link("current") == current
    if not confirmed:
        assert v.run("activate", "b", FP, NOW).returncode == 0 and v.run("confirm").returncode == 0
    assert v.run("accepted").stdout == _line(d)
    shutil.rmtree(str(v.root / "a"))
    v.slot("a", sequence=SEQ)
    assert "below the highest accepted" in _refused_and_unchanged(v, "a")
