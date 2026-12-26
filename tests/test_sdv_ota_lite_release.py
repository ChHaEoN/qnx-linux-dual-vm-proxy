"""test_sdv_ota_lite_release.py -- ota-lite's release checks, its may-run gate and its power-loss journal (sdv/ota).

What it holds:
  * the manifest's `ota` section: the statement source (ecr or a directory), the release key and the test key each by
    its public key's path and pin (release.key_pin's form), never one pin for both; a manifest without it has none
    of these checks (an image the manifest lacks is refused at step 4, no gate, no statement);
  * admission: an image the manifest lacks runs only when a statement for exactly that image_id verifies
    under the pinned key (release.openssl_problem first, then release.verify with a timezone-aware now, the manifest's
    pin and allow_test=False for a release; a test statement only under the test key's pin), names an app-class app of
    the manifest, and then passes compatibility (host_role, arch, compat.l4t against the L4T release file, the VSS
    generation digest, compat.ota_lite_min against OTA_LITE_VERSION) and anti-rollback (per kind, release or test: a
    sequence below that kind's installed one refused; a test statement refused while a release is installed and the
    release key pinned; a rollback is a fresh statement with a higher sequence). Every refusal comes before any pull of
    the app;
  * the statement lookup by sequence: with the ecr source
    the board pulls sdv-twin/releases:rel-NNNN (test-NNNN on a test-only manifest) at the manifest kind's spent
    sequence + 1, the tag twinctl's statement_tag() gives, and no other tag; a statement not of its tag's kind or
    sequence, or naming another image, is refused and spends nothing; one refused at compat or rolled back after its
    check spends its sequence; a record naming the installed image needs no lookup (L1-L17);
  * the may-run gate in an `ota` manifest: the ota-armed marker, the vehicle parked (Vehicle.Speed 0), the scenario lock
    free (and present), no measurement session, then the hour's bound;
  * the journal: written and synced before the stop, settled after the act; reconcile at the next start (and as its
    own command, which the boot unit runs) starts the recorded current image, or the rollback target when that one fails
    its check, never pulls, counts the hour's bound, keeps the journal for the next start when every check fails, settles
    the state's previous and raises the installed sequence as it settles the journal, writes a cut switch's result, and
    touches nothing while an `ota` manifest's measurement marker is set;
  * the boot unit ota-reconcile.service runs reconcile only and never starts Docker; install-reconcile.sh writes and
    removes it, under a stand-in root and a stand-in systemctl here, and refuses what `reconcile --check` refuses;
  * the texts that state the board-day traps (README, the unit's header, the module docstring);
  * ota-lite's hook to the Pi 5's push (H1-H18): one push, after the status write, only for an applied
    switch to an image admitted by a test statement with one companion and a sequence above the installed one, with
    the bytes ota-lite verified; never on a refused, rolled-back or running-image record, a release, reconcile, a
    failed status write or the installed statement named again; the lock, the error boundary, no retry. The push's stand-ins are
    test_sdv_ota_pi5.py's;
  * the spent sequence after a lapse (N1) and after an install below it (N10), and the admitting hold after a
    reconcile (N4).

The tests that sign make Ed25519 keys in pytest's tmp dir with openssl and skip, with the reason named, where openssl
lacks Ed25519; an old openssl is a stand-in executable. Docker, the AppState and speed source, sudo and systemctl are
stand-ins (test_sdv_ota.py's). Every digest, date, account id and host here is a documentation value.

Does not demonstrate: ota-lite on the Orin, a real registry pull of a statement image, a real power cut, the boot unit
installed on a board, or any secure OTA property beyond a signature check.
"""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import inspect
import io
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import threading
import time
import types
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence, Tuple

import pytest

import test_sdv_ota as base
import test_sdv_ota_pi5 as p5                    # the push's stand-ins (fake adb, docker and ip), for ota-lite's hook
from test_sdv_ota import APP, OTA_DIR, REGISTRY, S42, S43, Host, _unit_args, make_image

REPO = OTA_DIR.parent.parent
UNIT_FILE = OTA_DIR / "ota-reconcile.service"
INSTALL = OTA_DIR / "install-reconcile.sh"
L4T_LINE = b"# R39 (release), REVISION: 2.1, GCID: 0, BOARD: generic, EABI: aarch64, DATE: Thu Jan  1 00:00:00 UTC 2099\n"
OCI_LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


@pytest.fixture(scope="module")
def ota() -> Any:
    """The updater's modules and release.py, imported as the unit imports them: by name, from sdv/ota."""
    mods = {n: base._import(OTA_DIR, "ota_" + n) for n in ("lite", "manifest", "docker", "health")}
    return types.SimpleNamespace(release=base._import(OTA_DIR, "release"), **mods)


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


def _keypair(d: Path, name: str) -> Tuple[Path, Path]:
    d.mkdir(parents=True, exist_ok=True)
    key, pub = d / (name + ".pem"), d / (name + ".pub.pem")
    subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True, timeout=60)
    os.chmod(str(key), 0o600)
    subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout", "-out", str(pub)], check=True, capture_output=True, timeout=60)
    return key, pub


class SpeedSource(base.FakeSource):
    """The fake databroker with the speed leaf the may-run gate reads (a simulated vehicle value)."""

    def __init__(self, host: Host) -> None:
        super().__init__(host)
        self.speed: Any = 0
        self.speed_reads = 0

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        if list(paths) == ["Vehicle.Speed"]:
            self.speed_reads += 1
            if isinstance(self.speed, Exception):
                raise self.speed
            return {"Vehicle.Speed": self.speed}
        return super().read(paths)


class Rel:
    """A host with an `ota` manifest: keys, a statement directory, the L4T file, the VSS generation, the markers."""

    def __init__(self, ota: Any, host: Host, tmp: Path) -> None:
        self.ota, self.h, self.tmp = ota, host, tmp
        self.keys = tmp / "keys"
        self.rel_key, self.rel_pub = _keypair(self.keys, "release")
        self.test_key, self.test_pub = _keypair(self.keys, "test")
        self.other_key, self.other_pub = _keypair(self.keys, "other")
        self.pins = {k: ota.release.key_pin(p) for k, p in (("release", self.rel_pub), ("test", self.test_pub), ("other", self.other_pub))}
        self.sdir = tmp / "statements"
        self.sdir.mkdir()
        self.l4t = tmp / "nv_tegra_release"
        self.l4t.write_bytes(L4T_LINE)
        self.vss = tmp / "gen-manifest.json"
        self.vss.write_bytes(b'{"generation": 1}\n')
        self.armed = tmp / "ota-armed"
        self.armed.write_bytes(b"")
        self.measurement = tmp / "measurement"
        self.time_state = tmp / "time-state"
        self.time_state.write_bytes(b"network\n")
        self.work = tmp / "sign"
        self.work.mkdir()
        host.source = SpeedSource(host)
        self.v4, self.v5, self.v6 = make_image("v4", "arm64"), make_image("v5", "arm64"), make_image("v6", "arm64")
        for img, ver in ((self.v4, "1.3.0"), (self.v5, "1.4.0"), (self.v6, "1.5.0")):
            host.versions[img.image_id] = ver
            host.docker.pullable[self.app_ref(img)] = img.blobs()
        self.versions = {self.v4.image_id: "1.3.0", self.v5.image_id: "1.4.0", self.v6.image_id: "1.5.0"}
        self.write()

    @staticmethod
    def app_ref(img: Any) -> str:
        return REGISTRY + "/sdv-twin/" + APP + "@" + img.store_id

    def section(self) -> Dict[str, Any]:
        # as-listed: these tests start from images the manifest lists; the signed default is test_sdv_ota_update.py's
        return {"statements": {"via": "dir", "path": str(self.sdir)}, "listed": "as-listed",
                "release_key": {"pub": str(self.rel_pub), "pin": self.pins["release"]},
                "test_key": {"pub": str(self.test_pub), "pin": self.pins["test"]}}

    def write(self, role: str = "orin", arch: str = "arm64", section: Any = "default") -> None:
        m = self.h.manifest_dict(role, arch)
        if section is not None:
            m["ota"] = self.section() if section == "default" else section
            if m["ota"].get("parked") == "held":
                m.pop("bench", None)
        self.h.write_manifest(m)

    def statement(self, img: Any, seq: int = 1, test: bool = True, **over: Any) -> Dict[str, Any]:
        st: Dict[str, Any] = {
            "statement": "sdv-ota-release/1", "app": APP, "version": self.versions.get(img.image_id, "1.3.0"),
            "image_id": img.image_id, "manifest_digest": img.store_id, "arch": "arm64", "host_role": "orin",
            "compat": {"l4t": "R39.2.1", "vss_generation_digest": _sha(self.vss.read_bytes()), "ota_lite_min": "1.1.0"},
            "allowed_scenarios": [S42, S43], "sequence": seq, "companions": [], "not_after": "2099-12-31T00:00:00Z"}
        if test:
            st["test"] = True
        else:
            st["cloud_gate"] = {"record": "20991231-ota-s1", "run_id": "run-1"}
        for k, v in over.items():
            if k == "compat":
                st["compat"] = dict(st["compat"], **v)
            else:
                st[k] = v
        return st

    def sign(self, st: Dict[str, Any], key: Optional[Path] = None) -> Tuple[bytes, bytes]:
        data = self.ota.release.canonical(st)
        if key is None:
            key = self.test_key if st.get("test") else self.rel_key
        return data, self.ota.release.sign_bytes(data, key, workdir=str(self.work))

    def put(self, img: Any, seq: int = 1, test: bool = True, key: Optional[Path] = None, for_id: Optional[str] = None,
            **over: Any) -> Tuple[bytes, bytes]:
        data, sig = self.sign(self.statement(img, seq, test, **over), key)
        name = (for_id or img.image_id).split(":")[1]
        (self.sdir / (name + ".json")).write_bytes(data)
        (self.sdir / (name + ".sig")).write_bytes(sig)
        return data, sig

    def updater(self, **kw: Any) -> Any:
        args: Dict[str, Any] = dict(host_role="orin", arch="arm64", armed_marker=self.armed, measurement_marker=self.measurement,
                                    l4t_file=self.l4t, vss_gen=self.vss, time_state=self.time_state)
        args.update(kw)
        return self.h.updater(**args)

    def apply(self, img: Any, **kw: Any) -> Optional[str]:
        self.h.spool(img.image_id)
        return self.updater(**kw).poll_once()

    def pulled_app(self) -> List[str]:
        return [c[0][1] for c in self.h.docker.calls if c[0][:1] == ["pull"] and "/sdv-twin/" + APP + "@" in c[0][1]]

    def release_state(self) -> Dict[str, Any]:
        return json.loads((self.h.state / "release.json").read_text(encoding="utf-8"))


@pytest.fixture
def host(ota: Any, tmp_path_factory: Any) -> Any:
    """The stand-in host; after the test, no docker call of it named a sha256-<hex> statement tag (L11)."""
    h = Host(ota, tmp_path_factory.mktemp("ota"))
    yield h
    assert not [c[0] for c in h.docker.calls if any(":sha256-" in str(a) for a in c[0])], "a sha256- statement tag"


@pytest.fixture
def rh(ota: Any, host: Host, tmp_path_factory: Any) -> Rel:
    if MISSING:
        pytest.skip("openssl Ed25519: " + MISSING)
    return Rel(ota, host, tmp_path_factory.mktemp("rel"))


def refusals(host: Host) -> List[Tuple[str, str]]:
    return base.refusals(host)


# --- the manifest's ota section ------------------------------------------------------------------------------------

PIN_A, PIN_B = "sha256:" + "a" * 64, "sha256:" + "b" * 64


def _section(**over: Any) -> Dict[str, Any]:
    s: Dict[str, Any] = {"statements": {"via": "ecr"}, "release_key": {"pub": "/etc/sdv-local/release.pub.pem", "pin": PIN_A}}
    s.update(over)
    return {k: v for k, v in s.items() if v is not None}


def _with(section: Any) -> Dict[str, Any]:
    m = base._fixture()
    m["ota"] = section
    return m


def test_a_manifest_with_an_ota_section_loads(ota, tmp_path):
    for sec in (_section(), _section(test_key={"pub": "~/keys/test.pub.pem", "pin": PIN_B}),
                _section(release_key=None, test_key={"pub": "/k/test.pub.pem", "pin": PIN_B}),
                _section(statements={"via": "dir", "path": "/run/sdv-local/ota/statements"})):
        m = ota.manifest.load(base._write(tmp_path, _with(sec)), "orin", "arm64")
        assert m["ota"] == sec


def _ota_refusals() -> List[Any]:
    return [
        ("no key", _section(release_key=None)),
        ("one pin for both keys", _section(test_key={"pub": "/k/test.pub.pem", "pin": PIN_A})),
        ("one public key file for both", _section(test_key={"pub": "/etc/sdv-local/release.pub.pem", "pin": PIN_B})),
        ("a pin not of key_pin's form", _section(release_key={"pub": "/k/r.pub.pem", "pin": "sha256:" + "A" * 64})),
        ("a relative public key path", _section(release_key={"pub": "keys/r.pub.pem", "pin": PIN_A})),
        ("another statement source", _section(statements={"via": "s3"})),
        ("a directory source with no path", _section(statements={"via": "dir"})),
        ("an ecr source with a path", _section(statements={"via": "ecr", "path": "/x"})),
        ("no statement source", _section(statements=None)),
        ("a public key in another account's home", _section(release_key={"pub": "~root/k.pem", "pin": PIN_A})),
        ("a statement directory in another account's home", _section(statements={"via": "dir", "path": "~root/st"})),
        ("an extra key", _section(pi5={"x": 1})),
        ("a key with an extra field", _section(release_key={"pub": "/k/r.pub.pem", "pin": PIN_A, "test": True})),
    ]


@pytest.mark.parametrize("what,section", _ota_refusals(), ids=[w for w, _s in _ota_refusals()])
def test_the_ota_section_refuses(ota, tmp_path, what, section):
    with pytest.raises(ota.manifest.ManifestRefused):
        ota.manifest.load(base._write(tmp_path, _with(section)), "orin", "arm64")


# the refusals the loader's cross checks make, which the schema alone passes
CROSS_CHECKED = ("one pin for both keys", "one public key file for both", "a public key in another account's home",
                 "a statement directory in another account's home")


def test_the_validator_agrees_with_jsonschema_on_the_ota_section(ota):
    gate = base.importlib.import_module("twin_gate")
    py = gate.vss_venv()
    cases = [_with(_section()), _with(_section(test_key={"pub": "/k/t.pub.pem", "pin": PIN_B}))]
    cases += [_with(s) for w, s in _ota_refusals() if w not in CROSS_CHECKED]
    r = subprocess.run([str(py), "-B", "-c", base._ORACLE, str(ota.manifest.SCHEMA_FILE)], input=json.dumps(cases),
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-2000:]
    mine = [ota.manifest.validate(ota.manifest.load_schema(), c) == [] for c in cases]
    assert json.loads(r.stdout) == mine == [True, True] + [False] * (len(cases) - 2)


def test_the_version_constant_and_the_new_defaults(ota):
    lite = ota.lite
    assert ota.release.parse_time("2099-01-01T00:00:00Z")
    assert lite.OTA_LITE_VERSION == "1.3.1"
    assert lite.OTA_ARMED_MARKER == "/run/sdv-local/ota-armed"
    assert lite.MEASUREMENT_MARKER == "/run/sdv-local/measurement"
    assert lite.L4T_RELEASE_FILE == "/etc/nv_tegra_release"
    assert lite.SPEED_LEAF == "Vehicle.Speed"
    assert lite.RELEASES_REPO == "sdv-twin/releases"
    p = lite.build_parser()
    for cmd in (["run"], ["reconcile"], ["unit", "start"]):
        a = p.parse_args(cmd + ["--manifest", "m", "--host-role", "orin", "--arch", "arm64", "--state", "s"])
        assert (a.armed_marker, a.measurement_marker, a.l4t_file, a.vss_gen, a.openssl) == (
            "/run/sdv-local/ota-armed", "/run/sdv-local/measurement", "/etc/nv_tegra_release", None, "openssl")


# --- the L4T release ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,want", [
    (L4T_LINE, "R39.2.1"),
    (b"# R36 (release), REVISION: 4.7, GCID: 41, BOARD: generic, EABI: aarch64, DATE: x\n", "R36.4.7"),
    (b"# R36 (release), REVISION: 4, GCID: 41\n", None),
    (b"# R39 (release), REVISION: 21, GCID: 0\n", None),
    (b"# R36 (release), REVISION: 4.7.1, GCID: 41\n", None),
    (b"R36.4.7\n", None),
    (b"", None),
    (b"# R036 (release), REVISION: 4.7, GCID: 41\n", None),
])
def test_the_l4t_release_is_composed_from_the_release_and_the_revision(ota, tmp_path, text, want):
    p = tmp_path / "nv_tegra_release"
    p.write_bytes(text)
    if want is None:
        with pytest.raises(ValueError):
            ota.lite.l4t_release(p)
    else:
        assert ota.lite.l4t_release(p) == want


def test_a_missing_l4t_file_is_a_value_error(ota, tmp_path):
    with pytest.raises(ValueError):
        ota.lite.l4t_release(tmp_path / "none")


# --- admission by a statement ---------------------------------------------------------------------------

def test_without_an_ota_section_an_image_the_manifest_lacks_is_still_refused_at_step_4(host):
    stranger = host.stranger
    host.spool(stranger.image_id)
    assert host.updater().poll_once() == "refused"
    assert refusals(host) == [("4", "the image ID is no container entry of the manifest")]
    assert base.touching(host) == []
    assert not (host.state / "release.json").exists()


def test_an_image_the_manifest_lacks_runs_on_a_test_statement_under_the_test_key(rh):
    rh.put(rh.v4, seq=3)
    assert rh.apply(rh.v4) == "applied"
    assert rh.h.status()["image_id"] == rh.v4.image_id
    assert rh.pulled_app() == [rh.app_ref(rh.v4)]
    assert rh.release_state()["test"] == {"sequence": 3, "image_id": rh.v4.image_id}
    started = rh.h.docker.history[-1]
    assert started.labels == {"sdv.ota.app": APP, "sdv.ota.image": rh.v4.image_id} and started.ref == rh.app_ref(rh.v4)
    ev = [e for e in rh.h.log() if e["event"] == "statement"]
    assert ev and ev[-1]["ok"] is True and ev[-1]["sequence"] == 3 and ev[-1]["test"] is True


def test_a_release_statement_runs_under_the_release_key_with_allow_test_false(rh, ota, monkeypatch):
    seen: List[Dict[str, Any]] = []
    real = ota.release.verify

    def spy(data, sig, pub, now, pin, allow_test=False, openssl="openssl", workdir=None):
        seen.append({"pub": str(pub), "pin": pin, "allow_test": allow_test, "tz": now.utcoffset() is not None})
        return real(data, sig, pub, now, pin, allow_test=allow_test, openssl=openssl, workdir=workdir)
    monkeypatch.setattr(ota.release, "verify", spy)
    rh.put(rh.v4, seq=1, test=False)
    assert rh.apply(rh.v4) == "applied"
    assert seen == [{"pub": str(rh.rel_pub), "pin": rh.pins["release"], "allow_test": False, "tz": True}]


def test_a_test_statement_is_verified_with_the_test_pin_only(rh, ota, monkeypatch):
    seen: List[Tuple[str, bool]] = []
    real = ota.release.verify

    def spy(data, sig, pub, now, pin, allow_test=False, openssl="openssl", workdir=None):
        seen.append((pin, allow_test))
        return real(data, sig, pub, now, pin, allow_test=allow_test, openssl=openssl, workdir=workdir)
    monkeypatch.setattr(ota.release, "verify", spy)
    rh.put(rh.v4)
    assert rh.apply(rh.v4) == "applied"
    assert seen == [(rh.pins["test"], True)]


def _statement_refusals() -> List[Any]:
    return [
        ("no statement", lambda r: None, "no statement for this image"),
        ("a signature of another key", lambda r: r.put(r.v4, key=r.other_key), "does not verify"),
        ("a test statement signed with the release key", lambda r: r.put(r.v4, key=r.rel_key), "does not verify"),
        ("a release signed with the test key", lambda r: r.put(r.v4, test=False, key=r.test_key), "does not verify"),
        ("a statement for another image", lambda r: r.put(r.v5, for_id=r.v4.image_id), "names another image"),
        ("an expired statement", lambda r: r.put(r.v4, not_after="2001-01-01T00:00:00Z"), "not_after"),
        ("a signature file of 63 bytes",
         lambda r: (r.put(r.v4), (r.sdir / (r.v4.image_id.split(":")[1] + ".sig")).write_bytes(b"x" * 63)), "not 64 bytes"),
        ("an app the manifest does not list", lambda r: r.put(r.v4, app="other-app"), "no app-class entry"),
        ("a platform component's name", lambda r: r.put(r.v4, app="vss-claim-bridge"), "no app-class entry"),
    ]


def said_fault(rh):
    """The code of the updater's word for the board's fault record (sdv/cpp/faultlog), or None when it said nothing."""
    path = rh.h.status_dir / "fault.json"
    if not path.exists():
        return None
    data = path.read_bytes()
    word = json.loads(data)
    assert data == b'{"at":%d,"code":"%s"}' % (word["at"], word["code"].encode()) and len(data) < 64
    return word["code"]


@pytest.mark.parametrize("what", ["moving", "measurement", "pull", "no-l4t", "no-generation", "no-key", "no-room"])
def test_a_good_statement_that_waits_for_the_car_or_fails_by_the_car_is_no_security_event(rh, what, monkeypatch):
    rh.put(rh.v4)
    more: Dict[str, Any] = {}
    if what == "moving":
        rh.h.source.speed = 3.5
    elif what == "measurement":
        rh.measurement.write_bytes(b"")
    elif what == "pull":
        rh.h.docker.pullable.clear()
    elif what == "no-l4t":
        rh.l4t.unlink()
    elif what == "no-generation":
        more["vss_gen"] = None
    elif what == "no-key":
        rh.test_pub.unlink()
    else:
        def gone(*_a, **_k):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(rh.ota.release.tempfile, "TemporaryDirectory", gone)
    assert rh.apply(rh.v4, **more) == "refused"
    assert said_fault(rh) == ("release-unchecked" if what in ("no-key", "no-room") else None), refusals(rh.h)


@pytest.mark.parametrize("what,make,reason", _statement_refusals(), ids=[w for w, _m, _r in _statement_refusals()])
def test_a_statement_that_fails_is_refused_before_any_pull_of_the_app(rh, what, make, reason):
    make(rh)
    assert rh.apply(rh.v4) == "refused"
    found = refusals(rh.h)
    assert len(found) == 1 and found[0][0] == "statement" and reason in found[0][1], found
    assert rh.pulled_app() == [] and rh.h.docker.history == []
    assert rh.h.status() == {"image_id": None, "scenario": None, "result": "refused"}
    assert said_fault(rh) == (None if "no statement" in reason or "regular file" in reason else "release-refused")


def test_a_test_statement_with_no_test_key_pinned_is_refused(rh):
    sec = rh.section()
    del sec["test_key"]
    rh.write(section=sec)
    rh.put(rh.v4)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "a test statement, and the manifest pins no test key")]


def test_a_release_with_no_release_key_pinned_is_refused(rh):
    sec = rh.section()
    del sec["release_key"]
    rh.write(section=sec)
    rh.put(rh.v4, test=False)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "a release statement, and the manifest pins no release key")]


def test_a_test_statement_under_the_release_pin_is_never_allowed(rh):
    """The manifest names the release key's file as its test key under the release pin: the loader refuses one pin for
    both, so the one way to pass allow_test=True with the release pin is closed before any record."""
    sec = rh.section()
    sec["test_key"] = {"pub": str(rh.test_pub), "pin": rh.pins["release"]}
    rh.write(section=sec)
    with pytest.raises(rh.ota.manifest.ManifestRefused, match="one pin"):
        rh.updater()


def test_a_public_key_that_is_not_the_pinned_one_is_refused(rh):
    sec = rh.section()
    sec["test_key"] = {"pub": str(rh.other_pub), "pin": rh.pins["test"]}
    rh.write(section=sec)
    rh.put(rh.v4)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "the public key is not the pinned key")]
    assert said_fault(rh) == "release-refused"                 # a sign of tampering, not of a poor car


def test_an_openssl_older_than_3_is_named_before_any_verify(rh, tmp_path, ota, monkeypatch):
    stub = tmp_path / "openssl"
    stub.write_text("#!/bin/sh\necho 'OpenSSL 1.1.1w  11 Sep 2023'\n", encoding="utf-8")
    stub.chmod(0o755)
    calls: List[int] = []
    monkeypatch.setattr(ota.release, "verify", lambda *a, **k: calls.append(1))
    rh.put(rh.v4)
    assert rh.apply(rh.v4, openssl=str(stub)) == "refused" and said_fault(rh) == "release-unchecked"
    assert refusals(rh.h) == [("statement", "openssl is older than 3.0: Ed25519 with -rawin needs OpenSSL >= 3.0")]
    assert calls == [] and rh.pulled_app() == []


def test_a_statement_file_that_is_a_link_or_too_large_is_refused(rh, ota):
    data, sig = rh.put(rh.v4)
    name = rh.v4.image_id.split(":")[1]
    big = rh.sdir / (name + ".json")
    big.write_bytes(data + b" " * ota.release.MAX_BYTES)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1] == ("statement", "the statement file is over %d bytes" % ota.release.MAX_BYTES)
    real = rh.tmp / "real.json"
    real.write_bytes(data)
    big.unlink()
    big.symlink_to(real)
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "refused" and refusals(rh.h)[-1][0] == "statement"
    assert len(refusals(rh.h)) == 2 and rh.pulled_app() == []


@pytest.mark.skipif(os.name != "posix", reason="a directory opens read-only on POSIX only")
def test_a_statement_path_that_is_a_directory_is_refused_as_no_regular_file(rh):
    """_read_regular's own reason, not a later one."""
    rh.put(rh.v4)
    js = rh.sdir / (rh.v4.image_id.split(":")[1] + ".json")
    js.unlink()
    js.mkdir()
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "the statement file is not a regular file")] and rh.pulled_app() == []


def test_openssls_temp_directory_is_under_the_state_directory(rh, ota, monkeypatch):
    """release.verify gets the state directory as its workdir (README)."""
    seen: List[Any] = []
    real = ota.release.verify

    def spy(data, sig, pub, now, pin, allow_test=False, openssl="openssl", workdir=None):
        seen.append(workdir)
        return real(data, sig, pub, now, pin, allow_test=allow_test, openssl=openssl, workdir=workdir)
    monkeypatch.setattr(ota.release, "verify", spy)
    rh.put(rh.v4)
    assert rh.apply(rh.v4) == "applied"
    assert seen == [str(rh.h.state)]


def test_a_scenario_alone_is_paired_with_the_running_statement_images_allowed_scenarios(rh):
    rh.put(rh.v4, allowed_scenarios=[S42])
    assert rh.apply(rh.v4) == "applied"
    rh.h.marker.write_bytes(b"")
    rh.h.spool(None, S43)
    assert rh.updater().poll_once() == "refused"
    assert refusals(rh.h)[-1] == ("7", "the pair of image and scenario is not in the image's allowed_scenarios")
    rh.h.spool(None, S42)
    assert rh.updater().poll_once() == "applied"


# --- compatibility ------------------------------------------------------------------------------------------------

def _compat_refusals() -> List[Any]:
    return [
        ("another host role", lambda r: r.write(role="a1-metal"), {}, "host_role"),
        ("another arch", lambda r: r.write(arch="amd64"), {}, "arch"),
        ("another L4T release", lambda r: None, {"compat": {"l4t": "R39.2.0"}}, "L4T"),
        ("an L4T file that cannot be read", lambda r: r.l4t.unlink(), {}, "the L4T release file cannot be read"),
        ("an L4T file of another form", lambda r: r.l4t.write_bytes(b"R39.2.1\n"), {}, "first line is not"),
        ("an L4T revision of one part", lambda r: r.l4t.write_bytes(b"# R39 (release), REVISION: 2, GCID: 0\n"), {},
         "first line is not"),
        ("another VSS generation", lambda r: r.vss.write_bytes(b"{}"), {}, "VSS generation"),
        ("a VSS generation file that is missing", lambda r: r.vss.unlink(), {}, "the VSS generation file cannot be read"),
        ("an ota_lite_min above this ota-lite", lambda r: None, {"compat": {"ota_lite_min": "1.3.2"}}, "ota_lite_min"),
        ("an ota_lite_min of a higher major", lambda r: None, {"compat": {"ota_lite_min": "2.0.0"}}, "ota_lite_min"),
    ]


@pytest.mark.parametrize("what,setup,over,reason", _compat_refusals(), ids=[w for w, *_x in _compat_refusals()])
def test_a_statement_for_another_host_is_refused_at_compat_before_any_pull(rh, what, setup, over, reason):
    rh.put(rh.v4, **over)
    setup(rh)
    role = "a1-metal" if what == "another host role" else "orin"
    arch = "amd64" if what == "another arch" else "arm64"
    assert rh.apply(rh.v4, host_role=role, arch=arch) == "refused"
    found = refusals(rh.h)
    assert len(found) == 1 and found[0][0] == "compat" and reason in found[0][1], found
    assert rh.pulled_app() == []


def test_no_vss_generation_given_refuses_a_statement(rh):
    rh.put(rh.v4)
    assert rh.apply(rh.v4, vss_gen=None) == "refused"
    assert refusals(rh.h) == [("compat", "no --vss-gen: the stack's VSS generation cannot be compared")]


def test_an_ota_lite_min_equal_to_this_ota_lite_or_below_passes(rh):
    rh.put(rh.v4, compat={"ota_lite_min": "1.0.9"})
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=2, compat={"ota_lite_min": "1.1.0"})
    assert rh.apply(rh.v5) == "applied"


# --- anti-rollback ------------------------------------------------------------------------------------------------

def test_a_sequence_below_the_installed_one_is_refused_before_any_pull(rh):
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=4)
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h) == [("anti-rollback", "the statement's sequence 4 is below the installed sequence 5")]
    assert said_fault(rh) == "release-refused"
    assert rh.pulled_app() == [rh.app_ref(rh.v4)]


def test_an_equal_sequence_for_another_image_is_refused_and_for_the_same_image_passes(rh):
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=5)
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h)[-1] == ("anti-rollback", "the statement's sequence 5 is the installed one, for another image")
    _cut(rh.h)                                           # the app is gone; a record for v4 starts it again
    assert rh.apply(rh.v4) == "applied"


def test_a_rollback_is_a_fresh_statement_with_a_higher_sequence_naming_the_older_image(rh):
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=2)
    assert rh.apply(rh.v5) == "applied"
    rh.put(rh.v4, seq=3)                                 # the signed rollback statement: v4 again, above 2
    assert rh.apply(rh.v4) == "applied"
    assert (rh.release_state()["test"]["sequence"], rh.h.status()["image_id"]) == (3, rh.v4.image_id)


def test_the_sequence_is_the_kinds_not_the_apps_so_another_app_needs_a_newer_statement(rh):
    m = json.loads(rh.h.manifest_path.read_text(encoding="utf-8"))
    other = next(c for c in m["components"] if c["image_id"] == rh.h.v3.image_id)
    other["name"] = "overspeed-warning"
    other["pull"]["ref"] = other["pull"]["ref"].replace("/" + APP + "@", "/overspeed-warning@")
    rh.h.write_manifest(m)
    rh.put(rh.v4, seq=2)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=1, app="overspeed-warning")
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h)[-1] == ("anti-rollback", "the statement's sequence 1 is below the installed sequence 2")


def test_the_installed_sequence_rises_only_when_the_image_passed_its_check(rh):
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    rh.h.behaviour[rh.v5.image_id] = "silent"
    rh.put(rh.v5, seq=7)
    assert rh.apply(rh.v5) == "rolled-back"
    assert rh.release_state()["test"]["sequence"] == 1 and rh.h.status()["image_id"] == rh.v4.image_id
    rh.put(rh.v6, seq=2)
    assert rh.apply(rh.v6) == "applied"


def test_a_broken_statement_image_rolls_back_to_the_statement_image_before_it(rh):
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    rh.h.behaviour[rh.v5.image_id] = "exits"
    rh.put(rh.v5, seq=2)
    assert rh.apply(rh.v5) == "rolled-back"
    assert rh.h.started() == [rh.v4.image_id, rh.v5.image_id, rh.v4.image_id]
    assert rh.h.status()["image_id"] == rh.v4.image_id and said_fault(rh) == "rolled-back"


def test_an_admitted_image_is_no_app_entry_once_the_manifest_has_no_ota_section(rh):
    rh.put(rh.v4, allowed_scenarios=[S42])
    assert rh.apply(rh.v4) == "applied"
    rh.write(section=None)
    rh.h.marker.write_bytes(b"")
    rh.h.spool(None, S42)
    assert rh.updater().poll_once() == "refused"
    assert refusals(rh.h)[-1][0] == "7"
    rh.h.behaviour[rh.h.v2.image_id] = "silent"
    assert rh.apply(rh.h.v2) == "rolled-back"              # v4 is no rollback target: nothing is started after v2
    assert "sdv-ota-app" not in rh.h.docker.containers
    assert rh.h.started() == [rh.v4.image_id, rh.h.v2.image_id]


def test_a_manifest_image_moves_no_sequence_and_needs_no_statement(rh):
    rh.put(rh.v4, seq=4)
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.h.v1) == "applied"
    assert rh.release_state()["test"]["sequence"] == 4
    assert not [e for e in rh.h.log() if e["event"] == "statement" and e.get("image_id") == rh.h.v1.image_id]


def test_a_release_is_held_to_the_release_sequence_never_to_a_test_statements(rh):
    """The signer keeps one ledger per key and kind, so a release's first sequence (1) after test statements
    (here 3) is no rollback: each kind has its own installed sequence."""
    rh.put(rh.v4, seq=3)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=1, test=False)
    assert rh.apply(rh.v5) == "applied"
    st = rh.release_state()
    assert st["test"] == {"sequence": 3, "image_id": rh.v4.image_id}
    assert st["release"] == {"sequence": 1, "image_id": rh.v5.image_id}


def test_a_release_below_the_installed_release_is_refused(rh):
    rh.put(rh.v4, seq=5, test=False)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=4, test=False)
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h) == [("anti-rollback", "the statement's sequence 4 is below the installed sequence 5")]


def test_a_test_statement_never_replaces_an_installed_release_while_the_release_key_is_pinned(rh):
    rh.put(rh.v4, seq=3, test=False)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=4)                                 # gate-less, one above the release
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h) == [("anti-rollback", "a test statement, while a release is installed and the manifest pins the release key")]
    assert rh.pulled_app() == [rh.app_ref(rh.v4)]
    sec = rh.section()
    del sec["release_key"]                               # a test-statement day's manifest: the test key only
    rh.write(section=sec)
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "applied"
    rh.write()
    rh.put(rh.v6, seq=4, test=False)                     # the next release: held to the release's 3, not the test's 4
    assert rh.apply(rh.v6) == "applied"
    st = rh.release_state()
    assert (st["release"]["sequence"], st["test"]["sequence"]) == (4, 4)


def test_a_release_state_that_is_not_ota_lites_stops_the_run(rh):
    (rh.h.state / "release.json").write_text('{"version": 1, "sequence": "7"}', encoding="utf-8")
    with pytest.raises(ValueError, match="release state"):
        rh.updater()


# --- the statement image from the registry ---------------------------------------------------------------------------

def _layer(files: Dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for name, data in files.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return gzip.compress(buf.getvalue(), mtime=0)


def statement_image(files: Dict[str, bytes], layers: int = 1) -> Dict[str, bytes]:
    lay = _layer(files)
    cfg = json.dumps({"architecture": "arm64", "os": "linux", "rootfs": {"type": "layers"}}).encode()
    man = json.dumps({"schemaVersion": 2, "mediaType": base.OCI_MANIFEST,
                      "config": {"mediaType": base.OCI_CONFIG, "digest": _sha(cfg), "size": len(cfg)},
                      "layers": [{"mediaType": OCI_LAYER, "digest": _sha(lay), "size": len(lay)}] * layers}).encode()
    return {_sha(man): man, _sha(cfg): cfg, _sha(lay): lay}


def _ecr(rh: Rel, kinds: Sequence[str] = ("test",)) -> str:
    """The manifest's statement source set to ecr with the keys of `kinds` pinned; the first statement's reference (the
    lookup's kind is the manifest's, release when it pins the release key, else test)."""
    sec = rh.section()
    sec["statements"] = {"via": "ecr"}
    for kind in ("release", "test"):
        if kind not in kinds:
            del sec[kind + "_key"]
    rh.write(section=sec)
    return _tag_ref("rel-0001" if "release" in kinds else "test-0001")


def _tag_ref(tag: str) -> str:
    return REGISTRY + "/sdv-twin/releases:" + tag


def test_a_statement_is_pulled_from_the_releases_repository_with_the_credentials_directory(rh):
    ref = _ecr(rh)
    data, sig = rh.sign(rh.statement(rh.v4))
    rh.h.docker.pullable[ref] = statement_image({"statement.json": data, "statement.sig": sig})
    assert rh.apply(rh.v4) == "applied"
    pulls = [c for c in rh.h.docker.calls if c[0][:1] == ["pull"]]
    assert [c[0][1] for c in pulls] == [ref, rh.app_ref(rh.v4)]
    assert all(c[1] == {"DOCKER_CONFIG": str(rh.h.docker_config)} for c in pulls)
    assert REGISTRY not in json.dumps(rh.h.log())


@pytest.mark.parametrize("what,reason", [
    ("pull fails", "no statement under the next sequence's tag could be pulled (docker pull: exit 1)"),
    ("no statement file", "the statement image holds 0 files statement.json, not one"),
    ("two layers each with one", "the statement image holds 2 files statement.json, not one"),
    ("a directory entry", "statement.json in the statement image is not a regular file of at most 4096 bytes"),
    ("no signature file", "the statement image holds 0 files statement.sig, not one"),
    ("five layers", "the statement image has not 1 to 4 layers"),
    ("two image manifests", "the statement image's save holds 2 image manifests, not one"),
    ("a layer not in the save", "a layer of the statement image is not in its save"),
])
def test_a_statement_image_that_cannot_be_read_is_refused_before_any_pull_of_the_app(rh, what, reason):
    ref = _ecr(rh)
    data, sig = rh.sign(rh.statement(rh.v4))
    files = {"statement.json": data, "statement.sig": sig}
    if what == "no statement file":
        files = {"statement.sig": sig}
    if what == "no signature file":
        files = {"statement.json": data}
    if what != "pull fails":
        layers = {"two layers each with one": 2, "five layers": 5}.get(what, 1)
        rh.h.docker.pullable[ref] = statement_image(files, layers=layers)
    if what == "a directory entry":
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tf:
            ti = tarfile.TarInfo("statement.json")
            ti.type = tarfile.DIRTYPE
            tf.addfile(ti)
            ti = tarfile.TarInfo("statement.sig")
            ti.size = len(sig)
            tf.addfile(ti, io.BytesIO(sig))
        lay = gzip.compress(buf.getvalue(), mtime=0)
        blobs = statement_image(files)
        man_d = [d for d, b in blobs.items() if b"layers" in b][0]
        man = json.loads(blobs.pop(man_d))
        old = man["layers"][0]["digest"]
        blobs.pop(old)
        man["layers"][0] = {"mediaType": OCI_LAYER, "digest": _sha(lay), "size": len(lay)}
        mb = json.dumps(man).encode()
        blobs.update({_sha(mb): mb, _sha(lay): lay})
        rh.h.docker.pullable[ref] = blobs
    if what in ("two image manifests", "a layer not in the save"):
        blobs = rh.h.docker.pullable[ref]
        man_d = [d for d, b in blobs.items() if b'"schemaVersion"' in b][0]
        if what == "two image manifests":
            again = blobs[man_d] + b"\n"                             # the same manifest under a second digest
            blobs[_sha(again)] = again
        else:
            blobs.pop(json.loads(blobs[man_d])["layers"][0]["digest"])
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", reason)]
    assert rh.pulled_app() == [] and REGISTRY not in json.dumps(rh.h.log())


# --- the statement lookup by sequence ------------------------------------------------------

def _push(rh: Rel, img: Any, seq: int, test: bool, tag: str, key: Optional[Path] = None, **over: Any) -> str:
    """A signed statement for `img` standing under `tag` in the fake registry (twinctl's push); its reference."""
    data, sig = rh.sign(rh.statement(img, seq, test, **over), key)
    ref = _tag_ref(tag)
    rh.h.docker.pullable[ref] = statement_image({"statement.json": data, "statement.sig": sig})
    return ref


def _statement_pulls(rh: Rel) -> List[str]:
    return [c[0][1] for c in rh.h.docker.calls if c[0][:1] == ["pull"] and "/sdv-twin/releases:" in c[0][1]]


def _installed(rh: Rel, release: Any = None, test: Any = None, spent: Any = None, version: int = 3) -> None:
    """release.json written as a board left it: per kind (sequence, image) installed, and the spent sequences (version 3;
    version 2 is the form with no spent field)."""
    def inst(v: Any) -> Dict[str, Any]:
        return {"sequence": v[0], "image_id": v[1].image_id} if v else {"sequence": None, "image_id": None}
    doc: Dict[str, Any] = {"version": version, "release": inst(release), "test": inst(test), "admitted": {}}
    if version == 3:
        doc["spent"] = spent if spent is not None else {"release": release[0] if release else None,
                                                        "test": test[0] if test else None}
    (rh.h.state / "release.json").write_text(json.dumps(doc), encoding="utf-8")


def _spent(rh: Rel) -> Dict[str, Any]:
    return rh.release_state()["spent"]


def _spent_of(rh: Rel, kind: str) -> Any:
    """The kind's spent sequence, None also when no release.json was written yet."""
    return _spent(rh)[kind] if (rh.h.state / "release.json").exists() else None


def test_l1_the_first_install_pulls_rel_0001(rh):
    ref = _ecr(rh, ("release",))
    assert ref == REGISTRY + "/sdv-twin/releases:rel-0001"
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh) == [ref]
    assert rh.pulled_app() == [rh.app_ref(rh.v4)]
    st = rh.release_state()
    assert st["release"] == {"sequence": 1, "image_id": rh.v4.image_id} and st["spent"] == {"release": 1, "test": None}


@pytest.mark.parametrize("kinds,release,test,seq,tag", [
    (("release",), 7, 3, 8, "rel-0008"),
    (("release", "test"), 7, 3, 8, "rel-0008"),
    (("release",), 9999, 3, 10000, "rel-10000"),
    (("test",), 5, 2, 3, "test-0003"),
    (("release",), 998, 3, 999, "rel-0999"),
    (("test",), 5, 9998, 9999, "test-9999"),
    (("test",), 5, 9999, 10000, "test-10000"),
], ids=["release 7", "release 7, both keys pinned", "release 9999", "test 2, a test-only manifest", "release 998",
        "test 9998, a test-only manifest", "test 9999, a test-only manifest"])
def test_l2_the_lookup_is_the_kinds_spent_plus_one_in_at_least_four_digits(rh, kinds, release, test, seq, tag):
    _ecr(rh, kinds)
    _installed(rh, release=(release, rh.v5), test=(test, rh.v6))
    is_test = kinds == ("test",)
    _push(rh, rh.v4, seq, is_test, tag)
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh) == [_tag_ref(tag)]
    st = rh.release_state()
    kind, other = ("test", "release") if is_test else ("release", "test")
    assert st[kind] == {"sequence": seq, "image_id": rh.v4.image_id} and st["spent"][kind] == seq
    assert st[other]["sequence"] == (release if is_test else test)


@pytest.fixture(scope="module")
def twinctl() -> Any:
    """sdv/cloud/twinctl.py, loaded by path and read only: the tag form its `push --statement` gives."""
    import importlib.util
    name = "ota2b_twinctl_read_only"
    spec = importlib.util.spec_from_file_location(name, str(REPO / "sdv" / "cloud" / "twinctl.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


@pytest.mark.parametrize("seq", [1, 7, 9999, 10000, 2 ** 53 - 1])
@pytest.mark.parametrize("kind", ["release", "test"])
def test_l3_the_tag_is_twinctls_statement_tag(ota, twinctl, kind, seq):
    tw = twinctl
    st: Dict[str, Any] = {"statement": "sdv-ota-release/1", "sequence": seq}
    if kind == "test":
        st["test"] = True
    assert ota.lite.lookup_tag(kind, seq) == tw.statement_tag(st)
    assert ota.lite.STATEMENT_TAGS == tw.STATEMENT_TAGS


def test_l4_an_absent_tag_is_refused_at_statement_and_never_retried(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    before = len(rh.h.docker.calls)
    assert rh.apply(rh.v5) == "refused"
    assert refusals(rh.h) == [("statement", "no statement under the next sequence's tag could be pulled (docker pull: exit 1)")]
    later = [c[0] for c in rh.h.docker.calls[before:]]
    assert [c for c in later if c[0] in ("pull", "save", "load", "run", "stop", "rm")] == [["pull", _tag_ref("rel-0002")]]
    assert rh.h.status() == {"image_id": rh.v4.image_id, "scenario": None, "result": "refused"}
    st = rh.release_state()
    assert st["release"] == {"sequence": 1, "image_id": rh.v4.image_id} and st["spent"]["release"] == 1
    assert rh.updater().poll_once() is None                    # the same record: processed once, no retry
    assert _statement_pulls(rh) == [_tag_ref("rel-0001"), _tag_ref("rel-0002")]
    assert said_fault(rh) is None                              # nothing was refused: there was no statement


def test_l5_a_statement_under_the_next_tag_naming_another_image_is_refused(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v5, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "the statement names another image than the record, and no statement under the next "
                               "sequence's tag could be pulled (docker pull: exit 1)")]
    assert rh.pulled_app() == [] and rh.h.docker.history == []


@pytest.mark.parametrize("installed,tag,seq", [(None, "rel-0001", 2), (1, "rel-0002", 1), (1, "rel-0002", 3)],
                         ids=["n + 2 under rel-0001", "n under rel-0002", "n + 2 under rel-0002"])
def test_l6_a_statement_whose_own_sequence_is_not_its_tags_is_refused(rh, installed, tag, seq):
    _ecr(rh, ("release",))
    if installed:
        _installed(rh, release=(installed, rh.v6))
    _push(rh, rh.v4, seq, False, tag)
    assert rh.apply(rh.v4) == "refused"
    want = int(tag.split("-")[1])
    assert refusals(rh.h) == [("statement", "the statement's sequence %d is not its tag's %d: a misplaced push" % (seq, want))]
    assert rh.pulled_app() == [] and said_fault(rh) == "release-refused"
    assert _spent_of(rh, "release") == installed


def test_l6b_a_misplaced_sequence_under_a_test_tag_is_refused(rh):
    _ecr(rh, ("test",))
    _installed(rh, test=(1, rh.v6))
    _push(rh, rh.v4, 3, True, "test-0002")
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "the statement's sequence 3 is not its tag's 2: a misplaced push")]
    assert rh.pulled_app() == []
    assert _spent_of(rh, "test") == 1


def test_l7_a_statement_of_the_other_kind_than_its_tag_is_refused(rh):
    _ecr(rh, ("release", "test"))
    _push(rh, rh.v4, 1, True, "rel-0001")                       # a test statement under rel-: a misplaced push
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h) == [("statement", "a test statement under the tag rel-0001: a misplaced push")]
    _ecr(rh, ("test",))
    _push(rh, rh.v5, 1, False, "test-0001")                     # a release under test-
    assert rh.apply(rh.v5) == "refused"                         # refused for its key, before the kind check
    assert refusals(rh.h)[-1] == ("statement", "a release statement, and the manifest pins no release key")
    assert [r[0] for r in refusals(rh.h)] == ["statement", "statement"]
    assert rh.pulled_app() == [] and _spent_of(rh, "release") is None and _spent_of(rh, "test") is None


def test_l8_a_rollback_is_the_next_statement_naming_the_older_image(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    _push(rh, rh.v5, 2, False, "rel-0002")
    assert rh.apply(rh.v5) == "applied"
    _push(rh, rh.v4, 3, False, "rel-0003")
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0001"), _tag_ref("rel-0002"), _tag_ref("rel-0003")]
    st = rh.release_state()
    assert st["release"] == {"sequence": 3, "image_id": rh.v4.image_id} and st["spent"]["release"] == 3
    assert rh.h.status()["image_id"] == rh.v4.image_id


def test_l9_a_record_naming_the_installed_image_needs_no_lookup(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    before = len(rh.h.docker.calls)
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "applied"
    assert [c[0][0] for c in rh.h.docker.calls[before:] if c[0][0] == "pull"] == []
    assert [e for e in rh.h.log() if e["event"] == "running"][-1]["image_id"] == rh.v4.image_id
    assert rh.release_state()["release"]["sequence"] == 1


def test_l9b_the_installed_images_entry_outlives_two_manifest_images_and_a_save(rh):
    """v4 installed by rel-0001, then the manifest's v2 and v3 ran and rel-0002 was refused at compat (a save of
    release.json); a record naming v4 still takes its admitted entry, with no statement pulled."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.h.v2) == "applied"
    assert rh.apply(rh.h.v3) == "applied"
    _push(rh, rh.v5, 2, False, "rel-0002", compat={"l4t": "R39.2.0"})
    assert rh.apply(rh.v5) == "refused" and refusals(rh.h)[-1][0] == "compat"
    assert rh.v4.image_id in rh.release_state()["admitted"]
    pulls = len(_statement_pulls(rh))
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh)[pulls:] == []
    assert rh.h.status()["image_id"] == rh.v4.image_id


def test_l9_for_the_test_kind_a_record_naming_the_installed_test_image_needs_no_lookup(rh):
    _ecr(rh, ("test",))
    _push(rh, rh.v4, 1, True, "test-0001")
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.h.v2) == "applied"
    pulls = len(_statement_pulls(rh))
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh)[pulls:] == []


def test_l9b_for_the_test_kind_the_installed_images_entry_outlives_two_manifest_images_and_a_save(rh):
    _ecr(rh, ("test",))
    _push(rh, rh.v4, 1, True, "test-0001")
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.h.v2) == "applied"
    assert rh.apply(rh.h.v3) == "applied"
    _push(rh, rh.v5, 2, True, "test-0002", compat={"l4t": "R39.2.0"})
    assert rh.apply(rh.v5) == "refused" and refusals(rh.h)[-1][0] == "compat"
    assert rh.v4.image_id in rh.release_state()["admitted"]
    pulls = len(_statement_pulls(rh))
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh)[pulls:] == []
    assert rh.h.status()["image_id"] == rh.v4.image_id


def test_the_shortcut_is_the_lookup_kinds_installed_image_only(rh):
    """With both keys pinned the lookup kind is release; an installed test image is no shortcut."""
    rh.put(rh.v4, seq=1, test=True)
    assert rh.apply(rh.v4) == "applied"
    assert rh.release_state()["test"]["sequence"] == 1
    _ecr(rh, ("release", "test"))
    assert rh.apply(rh.h.v2) == "applied"
    assert rh.apply(rh.v4) == "refused"
    assert _statement_pulls(rh)[-1] == _tag_ref("rel-0001")


def test_a_verified_statement_whose_app_is_not_listed_spends_nothing(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001", app="no-such-app")
    assert rh.apply(rh.v4) == "refused"
    assert _spent_of(rh, "release") is None


def test_l10_a_manifest_pinning_both_keys_looks_up_rel_only(rh):
    _ecr(rh, ("release", "test"))
    _push(rh, rh.v4, 1, True, "test-0001")                      # a test statement standing in the repository too
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0001")]
    assert rh.release_state()["release"]["sequence"] == 1 and rh.release_state()["test"]["sequence"] is None


def test_l11_no_sha256_tag_is_ever_pulled_and_the_old_prefix_is_gone(rh, ota):
    assert not hasattr(ota.lite, "STATEMENT_TAG_PREFIX")
    _ecr(rh, ("release",))
    hexd = rh.v4.image_id.split(":")[1]
    rh.h.docker.pullable[REGISTRY + "/sdv-twin/releases:sha256-" + hexd] = rh.h.docker.pullable[rh.app_ref(rh.v4)]
    assert rh.apply(rh.v4) == "refused"
    assert not [c for c in rh.h.docker.calls if any(":sha256-" in str(a) for a in c[0])]
    assert _statement_pulls(rh) == [_tag_ref("rel-0001")]


def test_l13_a_rolled_back_statement_spends_its_sequence(rh):
    """The installed image and sequence stay n, the spent sequence is n + 1, the next lookup n + 2."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    rh.h.behaviour[rh.v5.image_id] = "silent"
    _push(rh, rh.v5, 2, False, "rel-0002")
    assert rh.apply(rh.v5) == "rolled-back"
    st = rh.release_state()
    assert st["release"] == {"sequence": 1, "image_id": rh.v4.image_id} and st["spent"]["release"] == 2
    assert rh.h.status()["image_id"] == rh.v4.image_id
    _push(rh, rh.v6, 3, False, "rel-0003")
    assert rh.apply(rh.v6) == "applied"
    assert _statement_pulls(rh)[-1] == _tag_ref("rel-0003")
    assert rh.release_state()["release"] == {"sequence": 3, "image_id": rh.v6.image_id}


def test_l14_the_tag_is_logged_and_the_registry_never(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    assert rh.apply(rh.v5) == "refused"
    pulls = [e for e in rh.h.log() if e["event"] == "statement-pull"]
    assert [(e["tag"], e["exit"]) for e in pulls] == [("rel-0001", 0), ("rel-0002", 1)]
    assert REGISTRY not in json.dumps(rh.h.log())


def test_l15_a_statement_refused_at_compat_spends_its_sequence(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001", compat={"l4t": "R39.2.0"})
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1][0] == "compat"
    st = rh.release_state()
    assert st["release"] == {"sequence": None, "image_id": None} and st["spent"]["release"] == 1
    spent_events = [e for e in rh.h.log() if e["event"] == "spent"]
    assert spent_events[-1]["kind"] == "release" and spent_events[-1]["sequence"] == 1
    _push(rh, rh.v5, 2, False, "rel-0002")
    assert rh.apply(rh.v5) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0001"), _tag_ref("rel-0002")]
    assert rh.release_state()["release"] == {"sequence": 2, "image_id": rh.v5.image_id}


@pytest.mark.parametrize("how", ["a signature of another key", "another image"])
def test_l16_a_statement_that_fails_to_verify_or_names_another_image_spends_nothing(rh, how):
    _ecr(rh, ("release",))
    if how == "another image":
        _push(rh, rh.v5, 1, False, "rel-0001")
    else:
        _push(rh, rh.v4, 1, False, "rel-0001", key=rh.other_key)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1][0] == "statement"
    assert _spent_of(rh, "release") is None
    _push(rh, rh.v6, 1, False, "rel-0001")                      # the next record looks up rel-0001 again
    assert rh.apply(rh.v6) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0001")] + [_tag_ref("rel-0002")] * (how == "another image") + [_tag_ref("rel-0001")]


def test_a_statement_that_fails_only_on_not_after_spends_its_sequence_and_is_never_applied(rh):
    """rel-0001 for v4 past its not_after is refused and spends 1, and v4 is not pulled; rel-0002 for v5 is
    then looked up and applied."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001", not_after="2001-01-01T00:00:00Z")
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1] == ("statement", "the statement's not_after has passed")
    assert rh.pulled_app() == [] and "sdv-ota-app" not in rh.h.docker.containers
    st = rh.release_state()
    assert st["release"] == {"sequence": None, "image_id": None} and st["spent"]["release"] == 1
    _push(rh, rh.v5, 2, False, "rel-0002")
    assert rh.apply(rh.v5) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0001"), _tag_ref("rel-0002")]
    assert rh.release_state()["release"] == {"sequence": 2, "image_id": rh.v5.image_id}


@pytest.mark.parametrize("ahead", [True, False], ids=["a clock ahead", "a clock behind"])
@pytest.mark.parametrize("word", [None, b"", b"own\n", b"own-step\n", b"orin\n", b"none\n", b"networks\n", b"\xff\n"])
def test_a_statement_is_not_judged_on_a_clock_the_network_did_not_set(rh, word, ahead):
    """Unless the time gate's word is `network`, nothing is fetched and nothing is spent: a good statement is not lost on a
    clock ahead, and a lapsed one is not admitted on a clock behind. The same record is taken by its tag once the clock is
    right."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001", **({} if ahead else {"not_after": "2098-01-01T00:00:00Z"}))
    right = rh.h.clock.wall0
    if ahead:
        rh.h.clock.wall0 = 4200000000.0
    rh.time_state.unlink()
    if word is not None:
        rh.time_state.write_bytes(word)
    assert rh.apply(rh.v4) == "refused"
    step, reason = refusals(rh.h)[-1]
    assert step == "may-run" and reason.startswith("the clock is not checked")
    assert _statement_pulls(rh) == [] and rh.pulled_app() == [] and "sdv-ota-app" not in rh.h.docker.containers
    assert not (rh.h.state / "release.json").exists()
    rh.h.clock.wall0 = right if ahead else 4100000000.0       # the clock set right: before, or past, the not_after
    rh.time_state.write_bytes(b"network\n")
    (rh.h.state / "processed").unlink()                       # `reprocess`
    assert rh.apply(rh.v4) == ("applied" if ahead else "refused")
    assert _statement_pulls(rh) == [_tag_ref("rel-0001")] and rh.release_state()["spent"]["release"] == 1


@pytest.mark.parametrize("role,word,taken", [
    ("orin", "network", True), ("orin", "own", False), ("orin", "own-step", False), ("orin", "orin", False),
    ("orin", "none", False), ("orin", None, False),
    ("pi4-linux", "orin", True), ("pi4-linux", "none", False), ("pi4-linux", "own", False),
    ("pi4-linux", "own-step", False), ("pi4-linux", "network", False),
    ("pi4-linux", None, False), ("pc", "network", True), ("pc", "orin", False)])
def test_each_time_state_word_on_each_device(rh, role, word, taken):
    """The Orin needs its server gate's `network`; the guest that follows the Orin needs its follower gate's `orin`. The
    statement format names the Orin alone today, so on another role a clock that is taken shows as the next refusal, compat."""
    rh.write(role)
    rh.put(rh.v4)
    rh.time_state.unlink()
    if word is not None:
        rh.time_state.write_bytes(word.encode() + b"\n")
    assert rh.apply(rh.v4, host_role=role) == ("applied" if taken and role == "orin" else "refused")
    if not taken:
        assert refusals(rh.h)[-1][0] == "may-run" and rh.pulled_app() == [] and not (rh.h.state / "release.json").exists()
    elif role != "orin":
        step, reason = refusals(rh.h)[-1]
        assert step == "compat" and "host_role" in reason


@pytest.mark.skipif(os.name != "posix", reason="runs the gate's sh")
def test_an_orin_on_its_own_clock_still_serves_and_the_guest_cannot_tell(rh, tmp_path):
    """The real gate on both hosts, the Orin with no network source: the Orin reads `own` and refuses, but it serves its
    time, so the guest's gate writes `orin` and the guest's clock counts as checked. The README says to read the
    Orin's state first."""
    gate = REPO / "sdv" / "timesync" / "guest" / "sdv-time-gate.sh"
    words = {}
    for name, answers, args in (("orin", "false", ["--server", "192.0.2.2", "192.0.2.3"]), ("guest", "true", ["--follower"])):
        d = tmp_path / name
        d.mkdir()
        chronyc = d / "chronyc"
        chronyc.write_text('#!/bin/sh\necho "$*" >>"%s/calls"\n[ "$1" != waitsync ] || %s\n' % (d, answers), encoding="ascii")
        chronyc.chmod(0o755)
        subprocess.run(["sh", str(gate)] + args, check=True, stdout=subprocess.DEVNULL, timeout=60,
                       env=dict(os.environ, SDV_TIME_CHRONYC=str(chronyc), SDV_TIME_STATE_DIR=str(d)))
        words[name] = (d / "state").read_text(encoding="ascii")
    assert words == {"orin": "own\n", "guest": "orin\n"}
    assert "allow 192.0.2.2" in (tmp_path / "orin" / "calls").read_text(encoding="ascii")       # it serves all the same
    rh.put(rh.v4)
    assert rh.apply(rh.v4, time_state=tmp_path / "orin" / "state") == "refused" and refusals(rh.h)[-1][0] == "may-run"
    rh.write("pi4-linux")
    (rh.h.state / "processed").unlink()                           # another host: the record is new to it
    assert rh.apply(rh.v4, host_role="pi4-linux", time_state=tmp_path / "guest" / "state") == "refused"
    assert refusals(rh.h)[-1][0] == "compat"                      # past the clock: the statement names the Orin
    readme = " ".join((REPO / "sdv" / "ota" / "README.md").read_text(encoding="utf-8").split())
    assert "The guest cannot know whether the Orin's own clock was checked" in readme


def test_a_manifest_image_and_the_installed_image_need_no_time_state(rh):
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    rh.time_state.unlink()
    assert rh.apply(rh.h.v1) == "applied"
    assert rh.apply(rh.v4) == "applied"


def test_the_time_state_is_the_time_gates_file_and_word(ota):
    gate = (REPO / "sdv" / "timesync" / "guest" / "sdv-time-gate.sh").read_text(encoding="utf-8")
    assert "dir=${SDV_TIME_STATE_DIR:-/run/sdv-time}\nstate=$dir/state\n" in gate and "finish network\n" in gate and "finish orin\n" in gate
    assert (ota.lite.TIME_STATE_FILE, ota.lite.TIME_STATE_NETWORK) == ("/run/sdv-time/state", "network")
    a = ota.lite.build_parser().parse_args(["run", "--manifest", "m", "--host-role", "orin", "--arch", "arm64", "--state", "s"])
    assert a.time_state == ota.lite.TIME_STATE_FILE


@pytest.mark.parametrize("how", ["another image", "a signature of another key", "another sequence than its tag"])
def test_a_lapsed_statement_with_another_fault_spends_nothing(rh, how):
    """Only a statement whose every other check is good spends on its not_after; a lapsed statement that also
    names another image, fails its signature or stands under another tag spends nothing (the lookup stays at rel-0001)."""
    _ecr(rh, ("release",))
    lapsed = "2001-01-01T00:00:00Z"
    if how == "another image":
        _push(rh, rh.v5, 1, False, "rel-0001", not_after=lapsed)
    elif how == "a signature of another key":
        _push(rh, rh.v4, 1, False, "rel-0001", key=rh.other_key, not_after=lapsed)
    else:
        _push(rh, rh.v4, 2, False, "rel-0001", not_after=lapsed)
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1][0] == "statement"
    assert _spent_of(rh, "release") is None
    assert rh.pulled_app() == []


def test_l17_a_release_state_from_before_ota2b_reads_spent_as_installed(rh):
    _ecr(rh, ("release",))
    _installed(rh, release=(4, rh.v6), version=2)
    _push(rh, rh.v4, 5, False, "rel-0005")
    assert rh.apply(rh.v4) == "applied"
    assert _statement_pulls(rh) == [_tag_ref("rel-0005")]
    st = rh.release_state()
    assert st["version"] == 3 and st["spent"] == {"release": 5, "test": None}


def test_the_dir_source_reads_the_installed_images_statement_again(rh):
    """L12: the installed-image shortcut is the ecr source's; with dir the statement is read again, so its loss refuses."""
    rh.put(rh.v4, seq=1, test=False)
    assert rh.apply(rh.v4) == "applied"
    for f in rh.sdir.iterdir():
        f.unlink()
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "refused"
    assert refusals(rh.h)[-1] == ("statement", "no statement for this image in the statement directory")


def test_a_statement_refused_at_anti_rollback_never_lowers_the_spent_sequence(rh):
    """The dir source: v4 at 5 and v5 at 6 applied, then v4's statement at 5 again is refused at anti-rollback; the spent
    sequence stays 6 and the state still loads (spent is never below installed)."""
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=6)
    assert rh.apply(rh.v5) == "applied"
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "refused" and refusals(rh.h)[-1][0] == "anti-rollback"
    assert rh.release_state()["spent"] == {"release": None, "test": 6}
    assert rh.updater().release["spent"]["test"] == 6


def test_a_release_state_whose_spent_is_below_its_installed_stops_the_run(rh):
    _installed(rh, release=(4, rh.v6), spent={"release": 3, "test": None})
    with pytest.raises(ValueError, match="release state"):
        rh.updater()


def test_a_version_3_release_state_with_no_spent_field_stops_the_run(rh):
    _installed(rh, release=(1, rh.v4), spent={"release": 1, "test": None})
    path = rh.h.state / "release.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    del doc["spent"]
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="release state"):
        rh.updater()


@pytest.mark.parametrize("what", ["a key more", "a key less", "a list", "a sequence with no image", "an image with no sequence",
                                  "a sequence that is a string", "a sequence of 0", "an image id of another form"])
def test_a_release_state_whose_installed_entry_has_another_shape_stops_the_run(rh, what):
    _installed(rh, release=(4, rh.v6))
    rh.updater()                                         # as written it is ota-lite's; each change below is the only fault
    path = rh.h.state / "release.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    inst = doc["release"]
    doc["release"] = {"a key more": dict(inst, note=""), "a key less": {"sequence": 4}, "a list": [4, inst["image_id"]],
                      "a sequence with no image": dict(inst, image_id=None), "an image with no sequence": dict(inst, sequence=None),
                      "a sequence that is a string": dict(inst, sequence="4"), "a sequence of 0": dict(inst, sequence=0),
                      "an image id of another form": dict(inst, image_id=inst["image_id"].upper())}[what]
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ValueError, match="release state"):
        rh.updater()


@pytest.mark.parametrize("spent", [{"release": None, "test": None}, {"release": 4}], ids=["null while installed", "a kind missing"])
def test_a_release_state_whose_spent_is_null_or_misses_a_kind_stops_the_run(rh, spent):
    _installed(rh, release=(4, rh.v6), spent=spent)
    with pytest.raises(ValueError, match="release state"):
        rh.updater()


# --- the may-run gate ---------------------------------------------------------------------------------------------

def _gate_cases() -> List[Any]:
    return [
        ("no ota-armed marker", lambda r: r.armed.unlink(), "the ota-armed marker is not set"),
        ("an ota-armed marker that is a dangling link",
         lambda r: (r.armed.unlink(), r.armed.symlink_to(r.tmp / "gone")), "the ota-armed marker is not set"),
        ("moving", lambda r: setattr(r.h.source, "speed", 3.5), "the vehicle is not parked"),
        ("no speed", lambda r: setattr(r.h.source, "speed", None), "the vehicle is not parked"),
        ("a boolean speed", lambda r: setattr(r.h.source, "speed", False), "the vehicle is not parked"),
        ("a speed read that fails", lambda r: setattr(r.h.source, "speed", RuntimeError("down")), "the vehicle is not parked"),
        ("the scenario lock held", None, "the scenario lock is held"),
        ("a measurement session", lambda r: r.measurement.write_bytes(b""), "a measurement session is marked"),
        ("a dangling measurement marker", lambda r: r.measurement.symlink_to(r.tmp / "gone"), "a measurement session is marked"),
        ("no scenario lock file", lambda r: r.h.lock.unlink(), "the scenario lock cannot be opened"),
    ]


@pytest.mark.parametrize("what,setup,reason", _gate_cases(), ids=[w for w, _s, _r in _gate_cases()])
@pytest.mark.parametrize("listed", [True, False], ids=["manifest-image", "statement-image"])
def test_the_may_run_gate_refuses_before_any_pull_of_the_app(rh, what, setup, reason, listed):
    img = rh.h.v2 if listed else rh.v4
    if not listed:
        rh.put(rh.v4)
    if setup is not None:
        setup(rh)
    holder = None
    if what == "the scenario lock held":
        holder = subprocess.Popen(["python3", "-c", "import fcntl,os,sys,time\nfd=os.open(sys.argv[1],os.O_RDONLY)\n"
                                   "fcntl.flock(fd,fcntl.LOCK_EX)\nprint('held',flush=True)\ntime.sleep(60)\n", str(rh.h.lock)],
                                  stdout=subprocess.PIPE)
        assert holder.stdout is not None and holder.stdout.readline().strip() == b"held"
    try:
        assert rh.apply(img) == "refused"
    finally:
        if holder is not None:
            holder.kill()
            holder.wait()
    found = refusals(rh.h)
    assert len(found) == 1 and found[0][0] == "may-run" and found[0][1].startswith(reason), found
    assert base.touching(rh.h) == [] and rh.h.docker.history == []


def test_the_gate_passes_with_every_condition_met_and_reads_the_speed_before_the_pull_and_before_the_stop(rh):
    assert rh.apply(rh.h.v2) == "applied"
    assert rh.h.source.speed_reads == 4                  # ... and right before and right after the stop


@pytest.mark.parametrize("change,reason", [
    (lambda r: r.armed.unlink(), "the ota-armed marker is not set"),
    (lambda r: setattr(r.h.source, "speed", 3.5), "the vehicle is not parked"),
    (lambda r: r.measurement.write_bytes(b""), "a measurement session is marked"),
], ids=["disarmed", "driving", "measuring"])
@pytest.mark.parametrize("listed", [True, False], ids=["manifest-image", "statement-image"])
def test_a_gate_that_closes_during_the_pull_and_the_proof_stops_nothing(rh, change, reason, listed):
    assert rh.apply(rh.h.v1) == "applied"
    img = rh.h.v2 if listed else rh.v4
    if not listed:
        rh.put(rh.v4)
    real, state = rh.h.docker.save_blobs, (rh.h.state / "state.json").read_bytes()

    def save_blobs(ref):
        change(rh)
        return real(ref)
    rh.h.docker.save_blobs = save_blobs
    before = len(rh.h.docker.history)
    assert rh.apply(img) == "refused"
    step, why = refusals(rh.h)[-1]
    assert step == "may-run" and why.startswith(reason)
    assert len(rh.h.docker.history) == before and rh.h.status()["image_id"] == rh.h.v1.image_id
    assert (rh.h.state / "state.json").read_bytes() == state and _journal(rh.h)["state"] == "settled"


def test_without_an_ota_section_no_gate_applies_but_that_there_is_a_speed(rh):
    rh.write(section=None)
    rh.armed.unlink()
    rh.measurement.write_bytes(b"")
    rh.h.source.speed = 9
    assert rh.apply(rh.h.v2) == "applied"          # driving, unarmed and beside a measurement
    assert rh.h.source.speed_reads == 1


def test_a_record_for_the_image_already_running_needs_no_gate(rh):
    assert rh.apply(rh.h.v1) == "applied"
    rh.armed.unlink()
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "applied"


def test_the_gate_comes_after_compat_and_before_the_hours_bound(rh):
    rh.put(rh.v4, compat={"l4t": "R1.0.0"})
    rh.armed.unlink()
    assert rh.apply(rh.v4) == "refused" and refusals(rh.h)[-1][0] == "compat"
    rh.put(rh.v4)
    rh.h.clock.t = 100.0
    u = rh.updater()
    u.state["starts"] = [rh.h.clock.time()] * 12
    u._save_state()
    assert base.ota_reprocess(rh.h)
    assert u.poll_once() == "refused" and refusals(rh.h)[-1][0] == "may-run"
    rh.armed.write_bytes(b"")
    assert base.ota_reprocess(rh.h)
    assert rh.updater().poll_once() == "refused" and refusals(rh.h)[-1][0] == "bounds"


# --- the journal and reconcile --------------------------------------------------------------------------------------

def _journal(host: Host) -> Dict[str, Any]:
    return json.loads((host.state / "journal.json").read_text(encoding="utf-8"))


def test_the_journal_is_written_and_synced_before_the_stop(host, ota, monkeypatch):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    synced: List[str] = []
    real_fsync = os.fsync

    def fsync(fd: int) -> None:
        try:
            synced.append(os.readlink("/proc/self/fd/%d" % fd))
        except OSError:
            synced.append("?")
        real_fsync(fd)
    monkeypatch.setattr(os, "fsync", fsync)
    at_stop: List[Any] = []
    real_stop = host.docker.stop

    def stop(name: str) -> Any:
        at_stop.append((_journal(host), list(synced)))
        return real_stop(name)
    host.docker.stop = stop
    host.spool(host.v2.image_id)
    assert host.updater().poll_once() == "applied"
    journal, synced_then = at_stop[0]
    assert journal["state"] == "switching" and journal["current"]["image_id"] == host.v2.image_id
    assert journal["rollback"]["image_id"] == host.v1.image_id
    tmp = str(host.state / ".journal.json.tmp")
    assert tmp in synced_then
    last_tmp = len(synced_then) - 1 - synced_then[::-1].index(tmp)
    assert str(host.state) in synced_then[last_tmp + 1:]          # the directory synced after the journal's rename


def test_the_journal_is_settled_after_the_act(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    host.spool(host.v2.image_id)
    assert host.updater().poll_once() == "applied"
    j = _journal(host)
    assert (j["state"], j["current"]["image_id"], j["rollback"]["image_id"]) == ("settled", host.v2.image_id, host.v1.image_id)
    host.behaviour[host.v3.image_id] = "silent"
    host.spool(host.v3.image_id)
    assert host.updater().poll_once() == "rolled-back"
    j = _journal(host)
    assert (j["state"], j["current"]["image_id"]) == ("settled", host.v2.image_id)


def test_a_record_refused_at_stop_leaves_a_settled_journal(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    host.docker.fail = {"stop", "rm"}
    host.spool(host.v2.image_id)
    assert host.updater().poll_once() == "refused"
    j = _journal(host)
    assert j["state"] == "settled" and j["current"]["image_id"] == host.v1.image_id


def _cut(host: Host) -> None:
    """A power cut: the app ran with --restart no, so after the reboot no container is left."""
    for c in host.docker.containers.values():
        if c.stopped_at is None:
            c.stopped_at = host.clock.t
    host.docker.containers.clear()


def _switching(host: Host) -> None:
    """v1 applied, then a power cut during v2's switch: v1 stopped and removed, v2 not yet started."""
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"

    class Cut(BaseException):
        pass
    real_run = host.docker.run

    def run(argv: Sequence[str]) -> Any:
        raise Cut()
    host.docker.run = run
    host.spool(host.v2.image_id)
    with pytest.raises(Cut):
        host.updater().poll_once()
    host.docker.run = real_run
    _cut(host)


def test_reconcile_after_a_cut_mid_switch_starts_the_journals_current_image_and_settles(host):
    _switching(host)
    assert _journal(host)["state"] == "switching"
    u = host.updater()
    assert u.reconcile() == "started"
    assert host.started()[-1] == host.v2.image_id and host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    j = _journal(host)
    assert (j["state"], j["current"]["image_id"], j["rollback"]["image_id"]) == ("settled", host.v2.image_id, host.v1.image_id)
    assert u.state["current"]["image_id"] == host.v2.image_id


def test_reconcile_starts_the_rollback_target_when_the_current_image_fails_its_check(host):
    _switching(host)
    host.behaviour[host.v2.image_id] = "silent"
    assert host.updater().reconcile() == "started"
    assert host.started()[-2:] == [host.v2.image_id, host.v1.image_id]
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    j = _journal(host)
    assert (j["state"], j["current"]["image_id"], j["rollback"]) == ("settled", host.v1.image_id, None)


def test_reconcile_after_a_plain_reboot_starts_the_settled_current_image(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    _cut(host)
    assert host.updater().reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def test_reconcile_with_the_current_image_running_starts_nothing(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    n = len(host.docker.history)
    assert host.updater().reconcile() == "running"
    assert len(host.docker.history) == n and "stop" not in base.touching(host)


def test_reconcile_with_no_journal_calls_no_docker_at_all(host):
    assert host.updater().reconcile() == "no-journal"
    assert host.docker.calls == []


def test_reconcile_never_pulls_and_skips_an_image_gone_from_the_store(host):
    _switching(host)
    host.docker.store.pop(host.v2.store_id)              # v2 came by tar: its store ID is its manifest digest
    before = len(host.docker.calls)
    assert host.updater().reconcile() == "started"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    assert not [c for c in host.docker.calls[before:] if c[0][:1] in (["pull"], ["load"], ["save"])]
    assert not [c for c in host.docker.calls[before:] if c[0][:1] == ["run"] and c[0][-1] == host.v2.store_id]
    assert [e["reason"] for e in host.log() if e["event"] == "reconcile-skip"] == ["not in the store: reconcile never pulls"]


def test_reconcile_keeps_the_journal_when_every_check_fails(host):
    _switching(host)
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    assert host.updater().reconcile() == "failed"
    assert "sdv-ota-app" not in host.docker.containers
    assert _journal(host)["state"] == "switching"
    host.behaviour.clear()
    assert host.updater().reconcile() == "started"


def test_reconcile_counts_the_hours_bound(host):
    _switching(host)
    u = host.updater()
    u.state["starts"] = [host.clock.time()] * 12
    u._save_state()
    assert host.updater().reconcile() == "bounds"
    assert "sdv-ota-app" not in host.docker.containers and _journal(host)["state"] == "switching"


def test_reconcile_with_nothing_startable_settles_with_none(host, ota):
    _switching(host)
    m = host.manifest_dict()
    m["components"] = [c for c in m["components"] if c["class"] != "app" or c["image_id"] == host.v3.image_id]
    host.write_manifest(m)
    assert host.updater().reconcile() == "none"
    j = _journal(host)
    assert (j["state"], j["current"], j["rollback"]) == ("settled", None, None)
    state = json.loads((host.state / "state.json").read_text(encoding="utf-8"))
    assert state["current"] is None and state["previous"] is None


def test_reconcile_refreshes_an_existing_status_and_writes_none_otherwise(host):
    _switching(host)
    before = host.status()
    assert before["image_id"] == host.v1.image_id
    assert host.updater().reconcile() == "started"
    assert host.status() == dict(before, image_id=host.v2.image_id)
    (host.status_dir / "status.json").unlink()
    _cut(host)
    assert host.updater().reconcile() == "started"
    assert host.status_bytes() is None


def test_reconcile_of_a_statement_image_uses_its_admitted_entry(rh):
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    _cut(rh.h)
    assert rh.updater().reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v4.image_id


class _Cut(BaseException):
    """A power cut inside a Docker call: nothing after it in the act runs."""


def _cut_inside(host: Host, what: str, image_id: str, updater: Any) -> None:
    """A record for `image_id` whose act is cut inside docker's `what` (stop or run), then the reboot (_cut)."""
    def cut(*_a: Any, **_k: Any) -> Any:
        raise _Cut()
    setattr(host.docker, what, cut)
    host.spool(image_id)
    try:
        with pytest.raises(_Cut):
            updater().poll_once()
    finally:
        delattr(host.docker, what)
    _cut(host)


def _cut_after_the_run(host: Host) -> None:
    """v1 applied, then ota-lite stopped (not the board) just after v2's container started, before its check: the journal
    says switching and v2 is running."""
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    real_run = host.docker.run

    def run(argv: Sequence[str]) -> Any:
        real_run(argv)
        raise _Cut()
    host.docker.run = run
    host.spool(host.v2.image_id)
    try:
        with pytest.raises(_Cut):
            host.updater().poll_once()
    finally:
        delattr(host.docker, "run")


def test_reconcile_of_a_switching_journal_checks_a_new_image_that_is_already_running(host):
    _cut_after_the_run(host)
    assert _journal(host)["state"] == "switching"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    runs = len(host.started())
    assert host.updater().reconcile() == "started"
    assert len(host.started()) == runs + 1 and host.docker.containers["sdv-ota-app"].image_id == host.v2.image_id
    assert _journal(host)["state"] == "settled"


def test_reconcile_with_an_app_container_that_cannot_be_removed_starts_nothing_and_exits_1(host, ota):
    _cut_after_the_run(host)
    host.docker.fail = {"stop", "rm"}
    before = len(host.docker.calls)
    assert host.updater().reconcile() == "stuck"
    assert [c for c in host.docker.calls[before:] if c[0][:1] == ["run"]] == []
    assert _journal(host)["state"] == "switching"
    args = ["reconcile", "--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--status-dir", str(host.status_dir), "--registry-file", str(host.registry_file), "--home", str(host.home)]
    assert ota.lite.main(args, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono,
                         wall=host.clock.time, sleep=host.clock.sleep, hook=host.hook) == 1
    assert [c for c in host.docker.calls[before:] if c[0][:1] == ["run"]] == []


def test_reconcile_starts_an_image_once_when_the_journals_current_is_its_rollback_target(host):
    _switching(host)
    cur = _journal(host)["current"]
    host.updater()._write_journal("switching", cur, cur)
    host.behaviour[host.v2.image_id] = "silent"
    before = len(host.docker.calls)
    assert host.updater().reconcile() == "failed"
    assert len([c for c in host.docker.calls[before:] if c[0][:1] == ["run"]]) == 1


def test_reconcile_after_a_cut_inside_the_stop_keeps_the_rollback_target_in_the_state(host):
    """The journal names v1 as the rollback target before the stop; the state got it only after. Reconcile settles the
    state as it settles the journal, so a later failed switch still goes back to v1."""
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    _cut_inside(host, "stop", host.v2.image_id, host.updater)
    assert host.updater().reconcile() == "started"
    state = json.loads((host.state / "state.json").read_text(encoding="utf-8"))
    assert state["previous"] == _journal(host)["rollback"] and state["previous"]["image_id"] == host.v1.image_id
    _cut(host)                                           # v2 is gone later (a crash)
    host.behaviour[host.v3.image_id] = "silent"
    host.spool(host.v3.image_id)
    assert host.updater().poll_once() == "rolled-back"
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id


def test_after_a_cut_switch_whose_rollback_target_started_the_status_says_rolled_back(host):
    _switching(host)
    host.behaviour[host.v2.image_id] = "silent"
    assert host.updater().reconcile() == "started"
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}


def test_after_a_cut_switch_whose_checks_all_failed_the_status_says_rolled_back_with_none_running(host):
    _switching(host)
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    assert host.updater().reconcile() == "failed"
    assert host.status() == {"image_id": None, "scenario": None, "result": "rolled-back"}


def test_after_a_cut_switch_the_status_is_written_where_none_exists(host):
    _switching(host)
    (host.status_dir / "status.json").unlink()           # /run empties at a reboot
    assert host.updater().reconcile() == "started"
    assert host.status() == {"image_id": host.v2.image_id, "scenario": None, "result": "applied"}


def test_after_a_plain_reboot_an_applied_version_that_gives_way_is_said_to_be_rolled_back(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    host.spool(host.v2.image_id)
    assert host.updater().poll_once() == "applied"
    _cut(host)
    host.behaviour[host.v2.image_id] = "silent"          # v2 fails its check at boot: the settled rollback, v1, starts
    assert host.updater().reconcile() == "started"
    assert host.status() == {"image_id": host.v1.image_id, "scenario": None, "result": "rolled-back"}


def test_reconcile_of_a_cut_statement_switch_raises_the_installed_sequence(rh):
    """v4 at 5 applied, v5's switch at 6 cut; reconcile starts v5, so v4's statement at 5 is now a rollback refused."""
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=6)
    _cut_inside(rh.h, "run", rh.v5.image_id, rh.updater)
    assert rh.updater().reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v5.image_id
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1] == ("anti-rollback", "the statement's sequence 5 is below the installed sequence 6")
    assert rh.release_state()["test"] == {"sequence": 6, "image_id": rh.v5.image_id}


def test_reconcile_starting_an_older_statement_image_never_lowers_the_installed_sequence(rh):
    """v4 at 5 and v5 at 6 applied; v5 crashes, so v6's switch at 7 keeps v4 as its rollback
    target; the switch is cut, v6 fails its check at reconcile and v4 starts: the installed sequence stays 6."""
    rh.put(rh.v4, seq=5)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=6)
    assert rh.apply(rh.v5) == "applied"
    rh.h.behaviour[rh.v5.image_id] = "exits"
    rh.h.clock.sleep(5.0)
    rh.put(rh.v6, seq=7)
    rh.h.behaviour[rh.v6.image_id] = "silent"
    _cut_inside(rh.h, "run", rh.v6.image_id, rh.updater)
    assert _journal(rh.h)["rollback"]["image_id"] == rh.v4.image_id
    assert rh.updater().reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v4.image_id
    assert rh.release_state()["test"] == {"sequence": 6, "image_id": rh.v5.image_id}


def test_reconcile_of_a_statement_image_the_manifest_now_lists_moves_no_sequence(rh):
    """v4 at 1 applied, v5's switch at 2 cut; the manifest then lists v5, and
    reconcile starting it leaves the installed sequence at 1 (a manifest image moves none)."""
    rh.put(rh.v4, seq=1)
    assert rh.apply(rh.v4) == "applied"
    rh.put(rh.v5, seq=2)
    _cut_inside(rh.h, "run", rh.v5.image_id, rh.updater)
    m = rh.h.manifest_dict("orin", "arm64")
    m["components"].append({"name": APP, "class": "app", "form": "container", "image_id": rh.v5.image_id,
                            "pull": {"via": "ecr", "ref": "<registry>/sdv-twin/" + APP + "@" + rh.v5.store_id,
                                     "manifest_digest": rh.v5.store_id},
                            "app_version": "1.4.0", "allowed_scenarios": [S42, S43], "added": "2099-01-01"})
    m["ota"] = rh.section()
    rh.h.write_manifest(m)
    before = rh.release_state()
    assert rh.updater().reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v5.image_id
    assert rh.release_state()["test"] == before["test"] == {"sequence": 1, "image_id": rh.v4.image_id}


def test_reconcile_of_a_statement_image_failing_its_check_after_a_cut_in_the_stop_spends_its_sequence(rh):
    """rel-0001's v4 applied, rel-0002's v5 switch cut inside docker stop (before the switch spends); at
    reconcile v5 starts, fails its check and v4 starts: spent is 2, and the next record looks up rel-0003."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    rh.h.behaviour[rh.v5.image_id] = "silent"
    _push(rh, rh.v5, 2, False, "rel-0002")
    _cut_inside(rh.h, "stop", rh.v5.image_id, rh.updater)
    assert rh.release_state()["spent"]["release"] == 1
    assert rh.updater().reconcile() == "started"
    checks = [(e["image_id"], e["ok"]) for e in rh.h.log() if e["event"] == "check"][-2:]
    assert checks == [(rh.v5.image_id, False), (rh.v4.image_id, True)]
    st = rh.release_state()
    assert st["release"] == {"sequence": 1, "image_id": rh.v4.image_id} and st["spent"]["release"] == 2
    _push(rh, rh.v6, 3, False, "rel-0003")
    assert rh.apply(rh.v6) == "applied"
    assert _statement_pulls(rh)[-1] == _tag_ref("rel-0003")


def test_reconcile_of_a_statement_image_passing_its_check_after_a_cut_in_the_stop_raises_the_installed_sequence(rh):
    """A power cut: rel-0002's v5 switch is cut inside docker stop, and at reconcile v5
    passes its check: reconcile's spend keeps v5's admitted entry, so the installed sequence rises to 2, and a record
    naming v5 after a manifest image takes that entry with no statement pull."""
    _ecr(rh, ("release",))
    _push(rh, rh.v4, 1, False, "rel-0001")
    assert rh.apply(rh.v4) == "applied"
    _push(rh, rh.v5, 2, False, "rel-0002")
    _cut_inside(rh.h, "stop", rh.v5.image_id, rh.updater)
    assert rh.release_state()["spent"]["release"] == 1
    assert rh.updater().reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v5.image_id
    st = rh.release_state()
    assert st["release"] == {"sequence": 2, "image_id": rh.v5.image_id} and st["spent"]["release"] == 2
    assert rh.v5.image_id in st["admitted"]
    pulls = len(_statement_pulls(rh))
    assert rh.apply(rh.h.v2) == "applied"
    assert rh.apply(rh.v5) == "applied"
    assert len(_statement_pulls(rh)) == pulls


def test_reconcile_in_an_ota_manifest_touches_nothing_while_a_measurement_is_marked(rh):
    assert rh.apply(rh.h.v1) == "applied"
    _cut(rh.h)
    rh.measurement.write_bytes(b"")
    before = len(rh.h.docker.calls)
    assert rh.updater().reconcile() == "measurement"
    assert [c for c in rh.h.docker.calls[before:] if c[0][:1] != ["container"]] == []
    assert _journal(rh.h)["current"]["image_id"] == rh.h.v1.image_id
    rh.measurement.unlink()
    assert rh.updater().reconcile() == "started"
    _cut(rh.h)
    rh.write(section=None)                               # without an `ota` section the marker is not read
    rh.measurement.write_bytes(b"")
    assert rh.updater().reconcile() == "started"


def test_reconcile_check_reads_the_arguments_and_calls_no_docker(host, ota):
    good = _good(host)
    assert ota.lite.main(["reconcile", "--check"] + good, docker=host.docker) == 0
    assert host.docker.calls == [] and not (host.state / "ota-lite.jsonl").exists()
    no_cpuset = [w for w in good if w not in ("--cpuset", "3,5")]
    assert ota.lite.main(["reconcile", "--check"] + no_cpuset, docker=host.docker) == 2
    assert host.docker.calls == []


def test_an_ota_manifest_needs_the_registry_file_even_with_no_ecr_entry(host, ota, capsys):
    """A statement-admitted image is pulled from the registry, so `run` reads the registry file for an `ota` manifest
    whose entries are all local-build or tar; it is refused before any Docker call."""
    m = host.manifest_dict()
    m["components"] = [c for c in m["components"] if c["pull"]["via"] != "ecr"]
    m["ota"] = _section()
    host.write_manifest(m)
    args = ["--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--registry-file", str(host.base / "no-registry.json"), "--home", str(host.home)]
    assert ota.lite.main(["run", "--once"] + args, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono,
                         wall=host.clock.time, sleep=host.clock.sleep, hook=host.hook) == 2
    assert "refused" in capsys.readouterr().err and host.docker.calls == []


def test_run_reconciles_at_its_start_and_the_reconcile_command_exits_0(host, ota, capsys):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    _cut(host)
    args = ["--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--spool-dir", str(host.spool_dir), "--status-dir", str(host.status_dir), "--runtime-dir", str(host.runtime),
            "--docker-config", str(host.docker_config), "--registry-file", str(host.registry_file), "--home", str(host.home)]
    kw = dict(docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono, wall=host.clock.time,
              sleep=host.clock.sleep, hook=host.hook)
    assert ota.lite.main(["reconcile"] + args, **kw) == 0
    assert "started" in capsys.readouterr().out
    _cut(host)
    assert ota.lite.main(["run", "--once"] + args, **kw) == 0
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    assert [e["outcome"] for e in host.log() if e["event"] == "reconcile"][-2:] == ["started", "started"]


def test_the_reconcile_command_exits_1_when_nothing_could_be_started(host, ota):
    _switching(host)
    host.behaviour[host.v1.image_id] = host.behaviour[host.v2.image_id] = "silent"
    args = ["reconcile", "--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--status-dir", str(host.status_dir), "--registry-file", str(host.registry_file), "--home", str(host.home)]
    assert ota.lite.main(args, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono,
                         wall=host.clock.time, sleep=host.clock.sleep, hook=host.hook) == 1


def test_unit_start_hands_the_unit_the_new_paths(host, ota):
    r = base.Runner(["inactive", "active"])
    extra = ["--armed-marker", "/run/x/armed", "--measurement-marker", "/run/x/m", "--l4t-file", "/etc/x", "--vss-gen", "/opt/g.json",
             "--time-state", "/run/x/time", "--feed-peer", "127.0.0.4"]
    assert ota.lite.main(base._unit_args(host, "pc") + extra, runner=r) == 0
    run = r.cmds[5]
    back = ota.lite.build_parser().parse_args(run[run.index("run"):])
    assert (back.armed_marker, back.measurement_marker, back.l4t_file, back.vss_gen) == ("/run/x/armed", "/run/x/m", "/etc/x", "/opt/g.json")
    assert back.time_state == "/run/x/time" and back.feed_peer == "127.0.0.4"


def test_the_updaters_first_line_says_whether_a_feed_peer_is_set_and_never_its_address(host, ota):
    for extra, said in ((["--feed-peer", "127.0.0.4"], True), ([], False)):
        args = ["reconcile", "--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
                "--status-dir", str(host.status_dir), "--registry-file", str(host.registry_file), "--home", str(host.home)]
        assert ota.lite.main(args + extra, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono,
                             wall=host.clock.time, sleep=host.clock.sleep, hook=host.hook) == 0
        assert [e["feed_peer"] for e in host.log() if e["event"] == "updater-start"][-1] is said
    assert "127.0.0.4" not in json.dumps(host.log())


def test_a_feed_peer_off_its_form_is_refused_before_the_unit_or_the_updater_starts(host, ota, capsys):
    for bad in ("203.0.113.7", "orin", "127.0.0.4/8", ""):
        r = base.Runner(["inactive", "active"])
        assert ota.lite.main(base._unit_args(host, "pc") + ["--feed-peer", bad], runner=r) == 2 and r.cmds == []
        assert "--feed-peer is not an IPv4 literal" in capsys.readouterr().err


# --- the boot unit and its installer -------------------------------------------------------------------

def _unit() -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for line in UNIT_FILE.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith(("#", "[")):
            k, _sep, v = line.partition("=")
            out.setdefault(k, []).append(v)
    return out


def test_the_boot_unit_runs_reconcile_only_after_docker_once_per_boot():
    """Type=exec (the boot is not held while it waits for the databroker), bounded by RuntimeMaxSec=1200."""
    u = _unit()
    assert u["Type"] == ["exec"] and u["RuntimeMaxSec"] == ["1200"] and "TimeoutStartSec" not in u
    assert u["ExecStart"] == ["/usr/bin/env ${OTA_PYTHON} -B ${OTA_LITE} reconcile $OTA_RECONCILE_ARGS"]
    assert u["EnvironmentFile"] == ["/etc/sdv-local/ota-reconcile.env"]
    assert u["After"] == ["docker.service"] and u["Requisite"] == ["docker.service"] and "Requires" not in u
    assert u["WantedBy"] == ["multi-user.target"] and u["NoNewPrivileges"] == ["yes"]
    assert "Restart" not in u and "RemainAfterExit" not in u
    assert [w for v in u["ExecStart"] for w in v.split() if w in ("run", "unit", "teardown", "reprocess", "check")] == []


def own_python(tmp: Path) -> str:
    """This Python under a name nobody else can write: the installer refuses one that others can, as a hosted runner's is."""
    p = tmp / "own-python"
    p.write_text('#!/bin/sh\nexec "%s" "$@"\n' % sys.executable, encoding="utf-8")
    p.chmod(0o755)
    return str(p)


def _install(tmp: Path, *args: str, root: Optional[Path] = None) -> Tuple[subprocess.CompletedProcess, List[str]]:
    log = tmp / "systemctl.log"
    stub = tmp / "systemctl"
    stub.write_text('#!/bin/sh\necho "$*" >> "%s"\n' % log, encoding="utf-8")
    stub.chmod(0o755)
    env = dict(os.environ, SDV_RECONCILE_ROOT=str(root if root is not None else tmp / "root"), SDV_SYSTEMCTL=str(stub))
    r = subprocess.run(["bash", str(INSTALL)] + list(args), capture_output=True, text=True, env=env, timeout=60)
    return r, log.read_text(encoding="utf-8").splitlines() if log.exists() else []


# the wait and the bound every install needs: each refusal case below carries them, so it is refused
# for its own fault and not for their absence
BOUND = ["--wait-databroker", "900", "--valid-until", time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 12 * 3600))]
GOOD = ["--manifest", "/home/u/ota/manifest.json", "--host-role", "orin", "--arch", "arm64", "--state", "/home/u/ota/state",
        "--cpuset", "3,5", "--registry-file", "/root/sdv/registry.json", *BOUND]


def _good(host: Host) -> List[str]:
    """Arguments `ota_lite.py reconcile --check` passes: an orin manifest, a state directory, a CPU list, the registry file
    its ecr entry needs. The installer runs that check with the Python it is given, so these are real files."""
    host.write_manifest(host.manifest_dict("orin", "arm64"))
    return ["--manifest", str(host.manifest_path), "--host-role", "orin", "--arch", "arm64", "--state", str(host.state),
            "--wait-databroker", "900", "--valid-until", _valid_until(), "--cpuset", "3,5", "--registry-file", str(host.registry_file)]


def _valid_until() -> str:
    """The installer's bound, an hour ahead of the real clock: it refuses one in the past or past 24 h."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() + 3600))


def test_install_writes_the_unit_and_its_environment_and_enables_it(host, tmp_path):
    (tmp_path / "root").mkdir()
    good = _good(host)
    r, calls = _install(tmp_path, "install", "--python", own_python(tmp_path), "--", *good)
    assert r.returncode == 0, r.stderr
    unit = tmp_path / "root" / "etc" / "systemd" / "system" / "ota-reconcile.service"
    env = tmp_path / "root" / "etc" / "sdv-local" / "ota-reconcile.env"
    assert unit.read_bytes() == UNIT_FILE.read_bytes()
    assert env.read_text(encoding="utf-8").splitlines() == [
        "OTA_PYTHON=" + own_python(tmp_path), "OTA_LITE=" + str(OTA_DIR / "ota_lite.py"), "OTA_RECONCILE_ARGS=" + " ".join(good)]
    assert stat_mode(unit) == stat_mode(env) == 0o644
    assert calls == ["daemon-reload", "enable ota-reconcile.service"]


def stat_mode(p: Path) -> int:
    return p.stat().st_mode & 0o777


@pytest.mark.parametrize("args", [
    ["install", "--python", "/opt/venv/bin/python", "--", "--manifest", "/a b", "--host-role", "orin", "--arch", "arm64", "--state", "/s",
     "--cpuset", "3,5", *BOUND],
    ["install", "--python", "/opt/venv/bin/python", "--", "--manifest", "/m", "--host-role", "orin", "--arch", "arm64", "--state", "$HOME",
     "--cpuset", "3,5", *BOUND],
    ["install", "--python", "/opt/venv/bin/python", "--", "--manifest", "/m", "--host-role", "orin", "--arch", "arm64", "--state", "/s%n",
     "--cpuset", "3,5", *BOUND],
    ["install", "--python", "/opt/venv/bin/python", "--", "run", "--manifest", "/m", "--host-role", "orin", "--arch", "arm64", "--state", "/s",
     "--cpuset", "3,5", *BOUND],
    *[["install", "--python", "/opt/venv/bin/python", "--", sub, "--manifest", "/m", "--host-role", "orin", "--arch", "arm64",
       "--state", "/s", "--cpuset", "3,5", *BOUND] for sub in ("reconcile", "unit", "teardown", "reprocess", "check")],
    ["install", "--python", "/opt/venv/bin/python", "--", "--host-role", "orin", "--arch", "arm64", "--state", "/s", "--cpuset", "3,5", *BOUND],
    ["install", "--python", "/opt/venv/bin/python", "--", *GOOD, "--once"],
    ["install", "--python", "/opt/venv/bin/python", "--", *GOOD, "--check"],
    ["install", "--python", "/opt/venv/bin/python", "--", "--manifest", "/m", "--host-role", "orin", "--arch", "arm64",
     "--state", "/s", *BOUND],
    ["install", "--python", "venv/bin/python", "--", *GOOD],
    ["install", "--", *GOOD],
    ["install", "--python", "/opt/venv/bin/python", *GOOD],
    ["frob"],
])
def test_install_refuses_and_writes_nothing(tmp_path, args):
    """The script's own refusals: its Python is a stand-in that accepts every argument, so `reconcile --check` refuses
    none of these and each refusal is the script's."""
    (tmp_path / "root").mkdir()
    accept = tmp_path / "python"
    accept.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    accept.chmod(0o755)
    r, calls = _install(tmp_path, *[str(accept) if a == "/opt/venv/bin/python" else a for a in args])
    assert r.returncode == 2, (r.stdout, r.stderr)
    assert calls == [] and list((tmp_path / "root").rglob("*")) == []


@pytest.mark.skipif(os.name != "posix", reason="a stand-in python by its shebang, and a relative path on one drive")
@pytest.mark.parametrize("how,reason", [("relative", "--python is not an absolute path"),
                                        ("with a space", "a character outside")])
def test_install_refuses_a_python_that_runs_but_is_relative_or_holds_a_space(tmp_path, how, reason):
    """A --python that exists and accepts every
    argument, so only the script's own check on P refuses it."""
    (tmp_path / "root").mkdir()
    where = tmp_path / ("my venv" if how == "with a space" else "venv")
    where.mkdir()
    accept = where / "python"
    accept.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    accept.chmod(0o755)
    p = os.path.relpath(str(accept)) if how == "relative" else str(accept)
    r, calls = _install(tmp_path, "install", "--python", p, "--", *GOOD)
    assert r.returncode == 2 and reason in r.stderr, (r.stdout, r.stderr)
    assert calls == [] and list((tmp_path / "root").rglob("*")) == []


REFUSED_FOR = {"the orin without --cpuset": "--cpuset is required", "an ota manifest without --registry-file": "reconcile refuses",
               "--once": "--once: reconcile runs once by itself", "--check among them": "--check among the arguments"}


@pytest.mark.parametrize("what", ["the orin without --cpuset", "an ota manifest without --registry-file", "--once",
                                  "--check among them"])
def test_install_refuses_what_reconcile_would_refuse_at_every_boot(host, tmp_path, what):
    args = _good(host)
    if what == "the orin without --cpuset":
        args = [w for w in args if w not in ("--cpuset", "3,5")]
    if what == "an ota manifest without --registry-file":
        m = host.manifest_dict("orin", "arm64")
        m["components"] = [c for c in m["components"] if c["pull"]["via"] != "ecr"]
        m["ota"] = _section()
        host.write_manifest(m)
        args = args[:args.index("--registry-file")]
    if what == "--once":
        args.append("--once")
    if what == "--check among them":
        args.append("--check")
    (tmp_path / "root").mkdir()
    r, calls = _install(tmp_path, "install", "--python", own_python(tmp_path), "--", *args)
    assert r.returncode == 2 and REFUSED_FOR[what] in r.stderr, (r.stdout, r.stderr)    # its own refusal, not another
    assert calls == [] and list((tmp_path / "root").rglob("*")) == []


def test_install_needs_no_cpuset_off_the_orin(host, tmp_path):
    args = ["--manifest", str(host.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(host.state),
            "--registry-file", str(host.registry_file), "--wait-databroker", "900", "--valid-until", _valid_until()]
    (tmp_path / "root").mkdir()
    r, calls = _install(tmp_path, "install", "--python", own_python(tmp_path), "--", *args)
    assert r.returncode == 0, r.stderr
    assert calls == ["daemon-reload", "enable ota-reconcile.service"]


def test_remove_disables_and_removes_both_files(host, tmp_path):
    (tmp_path / "root").mkdir()
    r, _calls = _install(tmp_path, "install", "--python", own_python(tmp_path), "--", *_good(host))
    assert r.returncode == 0, r.stderr
    (tmp_path / "systemctl.log").unlink()
    r, calls = _install(tmp_path, "remove")
    assert r.returncode == 0, r.stderr
    assert calls == ["stop ota-reconcile.service", "is-active ota-reconcile.service", "disable ota-reconcile.service",
                     "daemon-reload"]                           # stopped first
    assert [p for p in (tmp_path / "root").rglob("*") if p.is_file()] == []


def test_install_refuses_off_root_without_a_stand_in_root(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("runs as root")
    env = {k: v for k, v in os.environ.items() if k not in ("SDV_RECONCILE_ROOT",)}
    env["SDV_SYSTEMCTL"] = "/bin/false"
    r = subprocess.run(["bash", str(INSTALL), "install", "--python", "/opt/venv/bin/python", "--", *GOOD], capture_output=True,
                       text=True, env=env, timeout=60)
    assert r.returncode == 2 and "root" in r.stderr


def test_the_installed_files_and_the_unit_have_no_carriage_return_and_the_script_is_lf():
    for p in (UNIT_FILE, INSTALL):
        assert b"\r" not in p.read_bytes(), p


# --- what the texts must say (the board-day traps) -------------------------------------------------

README = OTA_DIR / "README.md"


@pytest.mark.parametrize("where,text", [
    ("README", "With the `ecr` source the statement is the next one: `sdv-twin/releases:rel-NNNN` (a test-statement day's "
               "`test-NNNN`), NNNN the spent sequence of the manifest's kind + 1, in at least four digits. A rollback is such a "
               "statement naming the older image."),
    ("README", "A statement that fails to verify or is absent spends nothing."),
    ("README", "No other statement is signed under that sequence."),
    ("README", "Sign from one side only (Windows or WSL)"),
    ("README", "The spent sequence moves only the `ecr`"),
    ("README", "`compat.ota_lite_min` is at most `OTA_LITE_VERSION` (1.3.1)."),
    ("module", "sdv-twin/releases:rel-NNNN (a test-statement day's test-NNNN), NNNN the spent sequence of the manifest's kind + 1, in "
               "at least four digits"),
    ("README", "and, with an `ota` section, every switch (may-run)"),
    ("README", "A record refused at `may-run` is not retried when the condition clears: run `reprocess` on the car. "
               "Selecting the same image again from the twin sends nothing new."),
    ("README", "A pulled statement image stays in the store"),
    ("README", "One pull of the app per record, and with the `ecr` statement source at most 16 pulls of statements in one poll before it."),
    ("README", "Reconcile is outside the may-run gate"),
    ("README", "after `teardown`, the next `run` or `unit start` starts the journal's current image again"),
    ("README", "a release-day manifest pins no `test_key`"),
    ("module", "one pull of the app per record, and with the ecr statement "
               "source at most STATEMENT_LOOKUPS pulls of statements in one poll before it"),
    ("module", "the state still names, each kind's installed image and the one being switched to"),
    ("README", "A statement that fails only on `not_after` (its signature, key, kind, sequence, image and app all good) spends "
               "its sequence, so the `ecr` lookup moves to the next tag, and its image is never applied."),
    ("module", "A statement that fails only on not_after (all else good) spends its sequence and is never applied"),
    ("unit", "Requisite=, not Requires=, so the unit never starts Docker itself"),
    ("unit", "install-reconcile.sh writes the drop-in ota-reconcile.service.d/cpus.conf with AllowedCPUs="),
    ("unit", "Type=exec, not oneshot: the boot (multi-user.target, the desktop) is not held while it waits"),
])
def test_the_texts_state_the_board_day_traps(ota, where, text):
    body = {"README": README.read_text(encoding="utf-8"), "unit": UNIT_FILE.read_text(encoding="utf-8"),
            "module": ota.lite.__doc__ or ""}[where]
    assert text in " ".join(body.split())


@pytest.mark.parametrize("where", ["README", "module"])
@pytest.mark.parametrize("text", ["sha256-<", "Until the owner settles the tag", "by the `dir` source only"])
def test_the_texts_hold_no_old_statement_tag(ota, where, text):
    """The sha256-<hex> statement tag, and any text that takes statements by the `dir` source only, stand in neither text."""
    body = {"README": README.read_text(encoding="utf-8"), "module": ota.lite.__doc__ or ""}[where]
    assert text not in " ".join(body.split())


# --- the spent sequence and the admitting hold (N1, N10, N4) -------------------------------------------------------

def test_n1_a_lapsed_test_statement_by_the_dir_source_spends_the_test_kind(rh):
    """N1: both keys pinned, the dir source: the lapse spends the statement's own kind, never the lookup's."""
    rh.put(rh.v4, seq=4, not_after="2000-01-01T00:00:00Z")
    assert rh.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1][0] == "statement"
    assert _spent(rh) == {"release": None, "test": 4}


def test_n10_an_install_below_the_spent_sequence_never_lowers_it(rh):
    """N10: a lapsed test statement spent 6; a test statement at 2 then installs: spent stays 6."""
    rh.put(rh.v5, seq=6, not_after="2000-01-01T00:00:00Z")
    assert rh.apply(rh.v5) == "refused"
    rh.put(rh.v4, seq=2)
    assert rh.apply(rh.v4) == "applied"
    st = rh.release_state()
    assert st["test"] == {"sequence": 2, "image_id": rh.v4.image_id} and st["spent"]["test"] == 6


def _cut_mid_switch(rh: Rel, u: Any, img: Any) -> None:
    """A power cut during `img`'s switch on updater `u`: the old app stopped and removed, `img` not yet started."""
    class Cut(BaseException):
        pass
    real_run = rh.h.docker.run

    def run(argv: Sequence[str]) -> Any:
        raise Cut()
    rh.h.docker.run = run
    rh.h.spool(img.image_id)
    with pytest.raises(Cut):
        u.poll_once()
    rh.h.docker.run = real_run
    _cut(rh.h)


def test_n4_the_admitting_hold_is_reset_after_a_reconcile_that_started(rh):
    assert rh.apply(rh.h.v1) == "applied"
    rh.put(rh.v4, seq=1)
    u = rh.updater()
    _cut_mid_switch(rh, u, rh.v4)
    u2 = rh.updater()
    assert u2.reconcile() == "started"
    assert u2._admitting is None
    assert rh.release_state()["test"]["sequence"] == 1


# --- the hook to the Pi 5's push -------------

FAKE_PUSH = r'''
import hashlib, json, os, signal, sys, time
rec, beh = %r, %r
b = json.load(open(beh)) if os.path.exists(beh) else {}
if b.get("ignore-term"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
data = b"" if b.get("no-read") else sys.stdin.buffer.read()
args = sys.argv[1:]
entry = {"argv0": sys.argv[0], "args": args, "cwd": os.getcwd(), "env": dict(os.environ), "stdin": data.hex(),
         "own_group": os.getpgrp() == os.getpid(), "fds": sorted(int(f) for f in os.listdir("/proc/self/fd")),
         "stdout": os.readlink("/proc/self/fd/1")}
if b.get("say"):
    sys.stderr.write(b["say"])
if b.get("child"):
    pid = os.fork()
    if pid == 0:
        time.sleep(60)
        os._exit(0)
    entry["child"] = pid
with open(rec, "a") as f:
    f.write(json.dumps(entry) + "\n")
if b.get("term-marker"):
    def on_term(signum, frame):                        # a push that tidies up within the grace
        time.sleep(0.5)
        with open(b["term-marker"], "w") as f:
            f.write("tidied up")
        os._exit(1)
    signal.signal(signal.SIGTERM, on_term)
if b.get("kill"):
    os.kill(os.getpid(), b["kill"])
if b.get("sleep"):
    time.sleep(b["sleep"])
result = b.get("result", "applied")
if b.get("status", True) and data:
    head, rest = data.split(b"\n", 1)
    st = json.loads(rest[:int(head.split()[1])])
    s = args[args.index("--state") + 1]
    with open(os.path.join(s, "pi5-status.json"), "w") as f:
        json.dump({"image_id": st["image_id"], "payload": st["companions"][0], "result": result}, f, separators=(",", ":"))
sys.exit(b.get("exit", 0 if result == "applied" else 1))
'''


class Hook:
    """The Orin's side of the Pi 5's push as ota-lite's hook sees it: a payload under <payloads>/<hex>, the serial
    file, /proc and /sys/class/net stand-ins, executable stand-ins for adb, docker and ip, and a stand-in push binary
    (pinned by its sha256 in the manifest's `pi5` section) that records its command line, environment, working directory
    and stdin, then writes pi5-status.json and exits as `behave` says. What the push does on the device is the push's
    (test_sdv_ota_pi5.py, the Python reference); here only what the hook hands over and how it reads the exit."""

    def __init__(self, rh: Rel) -> None:
        self.rh = rh
        tmp = rh.tmp / "pi5"
        self.payloads = tmp / "payloads"
        stage = p5._payload_dir(tmp / "stage", [("car_units_persist.sh", p5.FIRST_SCRIPT.read_bytes())], "car_units_persist.sh",
                                vhal=sorted([p5.ROW1, p5.ROW2]))
        self.digest = _sha((stage / "payload.lst").read_bytes())
        self.dir = self.payloads / self.digest.split(":")[1]
        self.payloads.mkdir()
        stage.rename(self.dir)
        self.serial = tmp / "pi5-serial"
        self.serial.write_bytes((p5.SERIAL + "\n").encode("ascii"))
        os.chmod(str(self.serial), 0o600)
        self.proc = tmp / "proc"
        (self.proc / "1").mkdir(parents=True)
        (self.proc / "1" / "cmdline").write_bytes(b"/sbin/init\0")
        self.sys_net = tmp / "sys-net"
        (self.sys_net / "eth0").mkdir(parents=True)
        self.bin = tmp / "bin"
        self.bin.mkdir()
        for name in ("orin-adb", "docker", "ip"):
            self.tool(self.bin / name)
        self.rec = tmp / "push-calls.jsonl"
        self.beh = tmp / "push-behave.json"
        self.kuksa = "127.0.0.1:55556"                          # not the default: what the Updater was given is handed over
        self.push = self.bin / "sdv-ota-pi5"
        self.push.write_text("#!%s -I\n" % sys.executable + FAKE_PUSH % (str(self.rec), str(self.beh)), encoding="utf-8")
        os.chmod(str(self.push), 0o755)
        rh.h.docker.prefix = [str(self.bin / "docker")]

    @staticmethod
    def tool(p: Path) -> None:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"#!/bin/sh\nexit 0\n")
        os.chmod(str(p), 0o755)

    def pin(self) -> str:
        return hashlib.sha256(self.push.read_bytes()).hexdigest()

    def section(self) -> Dict[str, str]:
        return {"serial_file": str(self.serial), "adb": str(self.bin / "orin-adb"), "payloads": str(self.payloads),
                "push": str(self.push), "push_sha256": self.pin()}

    def write(self, section: Any = "default") -> None:
        """The manifest as it stands, with the `pi5` section (None: without it)."""
        m = json.loads(self.rh.h.manifest_path.read_text(encoding="utf-8"))
        m.pop("pi5", None)
        if section is not None:
            m["pi5"] = self.section() if section == "default" else section
        self.rh.h.write_manifest(m)

    def behave(self, **b: Any) -> None:
        self.beh.write_text(json.dumps(b), encoding="utf-8")

    def kw(self) -> Dict[str, Any]:
        return {"proc": self.proc, "ip": str(self.bin / "ip"), "sys_net": self.sys_net, "kuksa": self.kuksa}

    def apply(self, img: Any) -> Optional[str]:
        return self.rh.apply(img, **self.kw())

    def poll(self) -> Optional[str]:
        return self.rh.updater(**self.kw()).poll_once()

    def spawns(self) -> List[Dict[str, Any]]:
        return [json.loads(ln) for ln in self.rec.read_text(encoding="utf-8").splitlines()] if self.rec.exists() else []

    def arg(self, name: str, i: int = -1) -> str:
        a = self.spawns()[i]["args"]
        return a[a.index(name) + 1]

    def status(self) -> Dict[str, Any]:
        return json.loads((self.rh.h.state / "pi5-status.json").read_text(encoding="ascii"))

    def has_status(self) -> bool:
        return (self.rh.h.state / "pi5-status.json").exists()

    def events(self) -> List[Dict[str, Any]]:
        return [e for e in self.rh.h.log() if e["event"] in ("pi5", "pi5-error", "pi5-skip")]

    def pi5_log(self) -> List[Dict[str, Any]]:
        p = self.rh.h.state / "ota-pi5.jsonl"
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines()] if p.exists() else []


@pytest.fixture
def hk(rh: Rel, monkeypatch: Any) -> Hook:
    if os.name != "posix" or not os.path.isdir("/proc/self/fd"):
        pytest.skip("the hand-over runs a binary from its descriptor under /proc/self/fd")
    p5.pin_adb_image(monkeypatch, p5._import("ota_pi5"))
    return Hook(rh)


def _three_keys(rh: Rel, result: str) -> None:
    st = json.loads(rh.h.status_bytes() or b"null")
    assert list(st) == ["image_id", "scenario", "result"] and st["result"] == result


def _frame(data: bytes, sig: bytes) -> bytes:
    return b"sdv-ota-pi5-handover/1 %d %d %s\n" % (len(data), len(sig), hashlib.sha256(data).hexdigest().encode()) + data + sig


def test_h1_a_test_statement_with_one_companion_hands_over_the_bytes_ota_lite_verified(rh, hk, ota):
    data, sig = rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    [s] = hk.spawns()
    assert bytes.fromhex(s["stdin"]) == _frame(data, sig)
    assert s["argv0"].startswith("/proc/self/fd/") and s["args"][0] == "push-verified"
    assert hk.arg("--payload") == str(hk.dir) and hk.arg("--serial-file") == str(hk.serial)
    assert hk.arg("--adb") == str(hk.bin / "orin-adb") and hk.arg("--docker") == str(hk.bin / "docker")
    assert hk.arg("--ip") == str(hk.bin / "ip") and hk.arg("--proc") == str(hk.proc)
    assert hk.arg("--state") == str(rh.h.state.resolve()) or hk.arg("--state") == os.path.abspath(str(rh.h.state))
    assert hk.arg("--armed") == os.path.abspath(str(rh.armed)) and hk.arg("--measurement") == os.path.abspath(str(rh.measurement))
    assert hk.arg("--adb-image") == p5.ADB_IMAGE_ID
    assert hk.arg("--kuksa") == hk.kuksa != "127.0.0.1:55555" and hk.arg("--repo") == str(ota.manifest.REPO)
    assert len(hk.arg("--test-key-pin")) == 64 and ":" not in hk.arg("--test-key-pin")
    assert "--docker-word" not in s["args"] and "--manifest" not in s["args"]
    assert all(os.path.isabs(hk.arg(k)) for k in ("--payload", "--state", "--serial-file", "--adb", "--docker", "--ip",
                                                   "--sys-net", "--proc", "--test-key", "--armed", "--measurement", "--repo"))
    assert hk.status() == {"image_id": rh.v4.image_id, "payload": hk.digest, "result": "applied"}
    _three_keys(rh, "applied")
    assert [(e["event"], e["image_id"], e["payload"], e["result"]) for e in hk.events()] == [
        ("pi5", rh.v4.image_id, hk.digest, "applied")]
    assert p5.SERIAL not in (rh.h.state / "ota-lite.jsonl").read_text(encoding="utf-8")


def _payload_release(hk, **over: Any) -> Dict[str, Any]:
    return dict({"test": False, "companions": [hk.digest], "compat": {"ota_lite_min": "1.3.0"},
                 "companion_gates": [{"companion": hk.digest, "record": "20991231-payload", "run_id": "run-1"}]}, **over)


def test_h1_a_release_with_a_gated_companion_is_handed_over_with_the_release_key(rh, hk, ota):
    """The push gets the key of the statement's kind and no other."""
    data, sig = rh.put(rh.v4, seq=1, **_payload_release(hk))
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    [s] = hk.spawns()
    assert bytes.fromhex(s["stdin"]) == _frame(data, sig)
    assert hk.arg("--release-key") == str(rh.rel_pub) and "sha256:" + hk.arg("--release-key-pin") == rh.pins["release"]
    assert "--test-key" not in s["args"] and "--test-key-pin" not in s["args"]
    assert [(e["event"], e["result"]) for e in hk.events()] == [("pi5", "applied")]


def test_h1_a_release_whose_companion_has_no_gate_switches_nothing(rh, hk):
    rh.put(rh.v4, seq=1, **_payload_release(hk, companion_gates=[{"companion": "sha256:" + "7" * 64, "record": "r", "run_id": "r"}]))
    hk.write()
    assert hk.apply(rh.v4) == "refused" and hk.spawns() == []


@pytest.mark.parametrize("rule", ["speed", "standstill", "secured"])
def test_h1_the_push_is_given_the_manifests_rule_of_parked(rh, hk, ota, monkeypatch, rule):
    monkeypatch.setattr(ota.lite, "is_parked", lambda *_a: True)
    monkeypatch.setattr(rh, "section", lambda real=rh.section: dict(real(), parked=rule))
    rh.write()
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    [s] = hk.spawns()
    assert ("--parked" in s["args"]) == (rule != "speed") and (rule == "speed" or hk.arg("--parked") == rule)


def test_h1_the_push_runs_with_the_fixed_environment_its_own_group_the_state_dir_and_no_serial(rh, hk, monkeypatch):
    """PATH and LANG only (the Python stand-in may add its own LC_CTYPE coercion), cwd the state directory, a
    process group of its own, no descriptor but stdio and its own; no serial or address on the command line."""
    monkeypatch.setenv("SDV_SECRET_PROBE", "x")
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    [s] = hk.spawns()
    assert s["env"]["PATH"] == "/usr/sbin:/usr/bin:/sbin:/bin" and s["env"]["LANG"] == "C"
    assert set(s["env"]) <= {"PATH", "LANG", "LC_CTYPE"}
    assert os.path.realpath(s["cwd"]) == os.path.realpath(str(rh.h.state)) and s["own_group"]
    assert len([f for f in s["fds"] if f > 2]) <= 2           # its own descriptor and the listing's
    text = " ".join(s["args"])
    assert p5.SERIAL not in text and p5.SERIAL.split(":")[0] not in text


def test_h1b_a_pi5_section_of_home_paths_is_put_under_the_updaters_home(rh, hk):
    """The section's paths may be '~/' paths; the hook puts each under the Updater's home before the spawn."""
    home = Path(rh.h.home)
    (home / "sdv-ota").mkdir()
    hk.payloads.rename(home / "sdv-ota" / "pi5")
    hk.serial.rename(home / "sdv-ota" / "pi5-serial")
    Hook.tool(home / "bin" / "orin-adb")
    (home / "bin" / "sdv-ota-pi5").write_bytes(hk.push.read_bytes())
    os.chmod(str(home / "bin" / "sdv-ota-pi5"), 0o755)
    data, sig = rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write({"serial_file": "~/sdv-ota/pi5-serial", "adb": "~/bin/orin-adb", "payloads": "~/sdv-ota/pi5",
              "push": "~/bin/sdv-ota-pi5", "push_sha256": hk.pin()})
    assert hk.apply(rh.v4) == "applied"
    assert hk.arg("--payload") == str(home / "sdv-ota" / "pi5" / hk.digest.split(":")[1])
    assert hk.arg("--serial-file") == str(home / "sdv-ota" / "pi5-serial") and hk.arg("--adb") == str(home / "bin" / "orin-adb")
    assert hk.arg("--home") == str(home) and bytes.fromhex(hk.spawns()[0]["stdin"]) == _frame(data, sig)


def test_h1c_in_the_unit_ota_lite_is_root_and_runs_the_deploy_logins_push_binary(rh, hk, ota, monkeypatch):
    """The unit runs ota-lite as root, where this login is root: the deploy set, the push with it, is the login's whose
    home the Updater was given."""
    me = os.getuid()
    if me == 0:
        pytest.skip("root owns the stand-in: owned by root passes")
    monkeypatch.setattr(ota.lite.os, "getuid", lambda: 0)
    assert hk.push.stat().st_uid == Path(rh.h.home).stat().st_uid == me
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert [(e["event"], e["result"]) for e in hk.events()] == [("pi5", "applied")] and len(hk.spawns()) == 1


@pytest.mark.parametrize("companions", [1, 2], ids=["one companion", "two companions"])
def test_h1d_the_hook_runs_on_a_host_without_the_python_push(rh, hk, monkeypatch, companions):
    """ota_pi5.py is the reference and is never deployed: the hook imports neither it nor what only it needs."""
    for name in ("ota_pi5", "pi5_payload", "vhal_orin", "vhal_launch", "vhal_form"):
        monkeypatch.setitem(sys.modules, name, None)
    rh.put(rh.v4, seq=1, companions=[hk.digest, "sha256:" + "7" * 64][:companions])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    want = {1: "applied", 2: "refused"}[companions]
    assert [(e["event"], e.get("result")) for e in hk.events()] == [("pi5", want)]
    assert hk.status()["result"] == want and len(hk.spawns()) == 2 - companions
    if companions == 1:
        assert hk.arg("--adb-image") == p5.ADB_IMAGE_ID


def test_h2_a_rolled_back_image_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    rh.h.behaviour[rh.v4.image_id] = "silent"
    assert hk.apply(rh.v4) == "rolled-back"
    assert hk.spawns() == [] and not hk.has_status() and hk.events() == []


@pytest.mark.parametrize("step", ["statement", "compat", "anti-rollback", "may-run", "proof"])
def test_h3_a_record_refused_at_any_step_makes_no_push(rh, hk, step):
    if step == "anti-rollback":
        rh.put(rh.v5, seq=5)
        assert rh.apply(rh.v5) == "applied"
    rh.put(rh.v4, seq=3 if step == "anti-rollback" else 1, companions=[hk.digest],
           key=rh.other_key if step == "statement" else None,
           **({"compat": {"l4t": "R1.0.0"}} if step == "compat" else {}))
    hk.write()
    if step == "may-run":
        rh.armed.unlink()
    if step == "proof":
        blobs = rh.h.docker.pullable[rh.app_ref(rh.v4)]
        blobs[rh.v4.image_id] = blobs[rh.v4.image_id] + b" "
    assert hk.apply(rh.v4) == "refused"
    assert refusals(rh.h)[-1][0] == step
    assert hk.spawns() == [] and not hk.has_status() and hk.events() == []


def test_h4_a_record_naming_the_running_image_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    rh.put(rh.v4, seq=5, companions=[hk.digest])
    assert base.ota_reprocess(rh.h)
    assert hk.poll() == "applied"
    assert len(hk.spawns()) == 1 and [e["event"] for e in hk.events()] == ["pi5"]


def test_h5_no_pi5_section_makes_no_push_and_logs_one_line(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    assert hk.apply(rh.v4) == "applied"
    assert hk.spawns() == [] and not hk.has_status()
    ev = hk.events()
    assert len(ev) == 1 and ev[0]["event"] == "pi5-skip" and ev[0]["image_id"] == rh.v4.image_id


def test_h6_a_release_statement_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=1, test=False)
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.spawns() == [] and not hk.has_status() and hk.events() == []


def test_h7_two_companions_make_no_spawn_and_a_refused_status(rh, hk):
    other = "sha256:" + "7" * 64
    rh.put(rh.v4, seq=1, companions=[hk.digest, other])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.spawns() == []
    assert hk.status() == {"image_id": rh.v4.image_id, "payload": None, "result": "refused"}
    assert [(e["step"], e["reason"]) for e in hk.pi5_log() if e["event"] == "refused"] == [
        ("payload", "more than one companion: one payload per push")]
    _three_keys(rh, "applied")


def test_h7b_two_companions_while_a_push_holds_the_lock_leave_that_pushs_status(rh, hk):
    """The two-companion refusal writes pi5-status.json only under the push's lock: held, one log line names the lock
    and the running push's status stands."""
    rh.put(rh.v4, seq=1, companions=[hk.digest, "sha256:" + "7" * 64])
    hk.write()
    earlier = b'{"image_id": null, "payload": null, "result": "applied"}\n'
    (rh.h.state / "pi5-status.json").write_bytes(earlier)
    fd = p5._hold(rh.h.state / "ota-pi5.lock")
    try:
        assert hk.apply(rh.v4) == "applied"
    finally:
        os.close(fd)
    assert hk.spawns() == [] and (rh.h.state / "pi5-status.json").read_bytes() == earlier
    assert [(e["event"], e["result"], e["step"]) for e in hk.events()] == [("pi5", "refused", "lock")]
    _three_keys(rh, "applied")


def test_the_hooks_own_lock_and_refusal_are_ota_pi5s(tmp_path, ota):
    """The two-companion refusal is ota-lite's own lines (ota_pi5.py is not deployed): the lock's refusals, the log line and
    pi5-status.json are the reference's, byte for byte."""
    if os.name != "posix":
        pytest.skip("flock and FIFOs are POSIX's")
    ref = p5._import("ota_pi5")
    for what in ("free", "held", "a link", "a fifo", "a directory"):
        d = tmp_path / what
        d.mkdir()
        lock = d / "ota-pi5.lock"
        held = None
        if what == "held":
            held = p5._hold(lock)
        elif what == "a link":
            lock.symlink_to(tmp_path / "elsewhere")
        elif what == "a fifo":
            os.mkfifo(str(lock))
        elif what == "a directory":
            lock.mkdir()
        got = []
        for take, refused in ((ref.take_lock, ref.Stop), (ota.lite.pi5_lock, ota.lite.Refused)):
            try:
                fd = take(d)
                with pytest.raises(BlockingIOError):
                    p5._hold(lock)
                os.close(fd)
                got.append(None)
            except refused as exc:
                got.append((exc.step, exc.reason))
        assert got[0] == got[1] and (got[0] is None) == (what == "free"), what
        if held is not None:
            os.close(held)
    assert not (tmp_path / "elsewhere").exists()
    image, reason = "sha256:" + "a" * 64, "more than one companion: one payload per push"
    seen = []
    for name in ("python", "hook"):
        d = tmp_path / name
        d.mkdir()
        (d / "pi5-status.json").write_bytes(b"earlier")
        if name == "python":
            ref.remove_status(d)
            ref.refuse_here(d, lambda: 1000.1234, image, "payload", reason)
        else:
            ota.lite.pi5_refuse(d, lambda: 1000.1234, image, reason)
        seen.append([(p.name, p.read_bytes(), p.stat().st_mode) for p in sorted(d.iterdir())])
    assert seen[0] == seen[1] and [n for n, _b, _m in seen[0]] == ["ota-pi5.jsonl", "pi5-status.json"]
    for name, log in (("no log", "a link"), ("no write", "a directory")):
        d = tmp_path / name
        d.mkdir()
        if log == "a link":                                    # the log line is not owed: the status is
            (d / "ota-pi5.jsonl").symlink_to(tmp_path / "elsewhere")
            ota.lite.pi5_refuse(d, lambda: 1000.0, image, reason)
            assert json.loads((d / "pi5-status.json").read_bytes())["result"] == "refused"
        else:
            (d / "pi5-status.json").write_bytes(b"earlier")
            (d / ".pi5-status.json.tmp").mkdir()                # the write fails: the earlier result does not stand for it
            with pytest.raises(OSError):
                ota.lite.pi5_refuse(d, lambda: 1000.0, image, reason)
            assert not (d / "pi5-status.json").exists()
    assert not (tmp_path / "elsewhere").exists()


def test_h8_the_payload_directory_handed_over_is_the_companions_own(rh, hk):
    """The binary checks the directory (absent, of another digest: refused at payload, its lockstep); the hook names
    <payloads>/<hex of the companion>, never another."""
    other = "sha256:" + "7" * 64
    rh.put(rh.v4, seq=1, companions=[other])
    hk.write()
    hk.behave(result="refused")
    assert hk.apply(rh.v4) == "applied"
    assert hk.arg("--payload") == str(hk.payloads / other.split(":")[1])
    assert [(e["event"], e["result"]) for e in hk.events()] == [("pi5", "refused")]


@pytest.mark.parametrize("result", ["unreachable", "rolled-back", "refused"])
def test_h9_a_push_that_ends_unapplied_leaves_the_orins_result_and_is_never_retried(rh, hk, result):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(result=result)
    assert hk.apply(rh.v4) == "applied"
    assert hk.status()["result"] == result
    _three_keys(rh, "applied")
    assert [(e["event"], e.get("result")) for e in hk.events()] == [("pi5", result)]
    assert hk.poll() is None
    assert len(hk.spawns()) == 1
    _three_keys(rh, "applied")


@pytest.mark.parametrize("behave,want", [
    ({"exit": 7, "status": False}, ("pi5-error", "exit-7")),
    ({"kill": 9, "status": False}, ("pi5-error", "signal-9")),
    ({"exit": 1, "status": False}, ("pi5-error", "no-status")),
    ({"exit": 2, "status": False}, ("pi5", "refused")),
    ({"exit": 3, "status": False}, ("pi5", "refused")),
], ids=["exit-7", "signal-9", "exit-1-no-status", "exit-2-handover", "exit-3-lock"])
def test_h10_the_pushs_exit_is_mapped_by_kind_and_the_loop_goes_on(rh, hk, behave, want):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(**behave)
    assert hk.apply(rh.v4) == "applied"
    ev = hk.events()
    assert [(e["event"], e.get("error") or e.get("result")) for e in ev] == [want]
    if want[0] == "pi5-error":                                  # which companion failed: its image and its payload
        assert ev[0]["image_id"] == rh.v4.image_id and ev[0]["payload"] == hk.digest, ev
    if behave["exit" if "exit" in behave else "kill"] in (2, 3):
        assert ev[0]["step"] == {2: "handover", 3: "lock"}[behave["exit"]]
    assert hk.apply(rh.h.v2) == "applied"                       # the next record runs


@pytest.mark.parametrize("say,exit_,shown", [
    ("sdv-ota-pi5: usage: --kuksa is not HOST:PORT\n", 2, "usage: --kuksa is not HOST:PORT"),
    ("sdv-ota-pi5: handover: the hand-over ended before the bytes its header names\nmore\n", 2,
     "handover: the hand-over ended before the bytes its header names"),
    ("sdv-ota-pi5: the status could not be written (PermissionError): no result is recorded\n", 1,
     "the status could not be written (PermissionError): no result is recorded"),
    ("", 2, None), ("", 1, None),
    ("sdv-ota-pi5: usage: near %s\n" % p5.SERIAL, 2, None),
    ("sdv-ota-pi5: usage: near %s\n" % p5.SERIAL.split(":")[0], 2, None),
    ("sdv-ota-pi5: something else\n", 2, None), ("a loader's line\nsdv-ota-pi5: usage: x\n", 2, None),
    ("sdv-ota-pi5: usage: \x1b[2J\n", 2, None), ("sdv-ota-pi5: usage: " + "x" * 300 + "\n", 2, None),
    ("x" * (1 << 20), 2, None)],
    ids=["usage", "handover", "status", "silent-2", "silent-1", "a serial", "an address", "another text", "a second line",
         "an escape", "too long", "a flood"])
def test_f1_the_pushs_one_line_is_the_reason_only_in_its_own_form(rh, hk, say, exit_, shown):
    """An exit 2, or a 1 with no status, has its cause on the push's stderr only; the `pi5` line holds it when it
    is of the push's own texts, never anything else."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(exit=exit_, status=False, say=say)
    assert hk.apply(rh.v4) == "applied"
    [e] = hk.events()
    if exit_ == 2:
        assert (e["event"], e["result"], e["step"]) == ("pi5", "refused", "handover")
        assert e["reason"] == (shown or "the push refused its command line or the hand-over")
    else:
        assert (e["event"], e["error"], e.get("reason")) == ("pi5-error", "no-status", shown)


def test_h10_an_error_in_the_hook_is_logged_by_kind_and_the_loop_goes_on(rh, hk, ota, monkeypatch):
    def boom(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("near %s" % p5.SERIAL)
    monkeypatch.setattr(ota.lite, "pi5_spawn", boom)
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert [(e["event"], e.get("error")) for e in hk.events()] == [("pi5-error", "RuntimeError")]
    assert p5.SERIAL not in (rh.h.state / "ota-lite.jsonl").read_text(encoding="utf-8")
    assert hk.apply(rh.h.v2) == "applied"


def test_h10b_the_hook_takes_no_lock_and_leaves_the_earlier_status_to_the_push(rh, hk):
    """The spawn path takes no lock (the binary takes it; exit 3 when held) and removes no status itself."""
    first = b'{"image_id":null,"payload":null,"result":"applied"}'
    (rh.h.state / "pi5-status.json").write_bytes(first)
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(exit=3, status=False)
    fd = p5._hold(rh.h.state / "ota-pi5.lock")
    try:
        assert hk.apply(rh.v4) == "applied"
    finally:
        os.close(fd)
    assert len(hk.spawns()) == 1
    assert (rh.h.state / "pi5-status.json").read_bytes() == first
    assert [(e["event"], e["result"], e["step"]) for e in hk.events()] == [("pi5", "refused", "lock")]


def test_h11_reconcile_after_a_cut_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.h.v1) == "applied"
    u = rh.updater(**hk.kw())
    _cut_mid_switch(rh, u, rh.v4)
    assert u.reconcile() == "started"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v4.image_id
    assert hk.spawns() == [] and not hk.has_status()


def test_h12_the_hook_runs_after_the_status_is_written(rh, hk, ota, monkeypatch):
    seen: List[Any] = []
    real = ota.lite.pi5_spawn

    def spy(*a: Any, **kw: Any) -> Any:
        seen.append(rh.h.status())
        return real(*a, **kw)
    monkeypatch.setattr(ota.lite, "pi5_spawn", spy)
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert seen == [{"image_id": rh.v4.image_id, "scenario": None, "result": "applied"}]


def test_h13_the_push_gets_the_bytes_ota_lite_verified_never_a_second_read(rh, hk, ota, monkeypatch):
    data, sig = rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    real = ota.release.verify
    calls: List[int] = []

    def verify(*a: Any, **kw: Any) -> Any:
        out = real(*a, **kw)
        calls.append(1)
        if len(calls) == 1:                                     # ota-lite's read: the file is replaced after it
            rh.put(rh.v4, seq=1, companions=[hk.digest], allowed_scenarios=[S42])
        return out
    monkeypatch.setattr(ota.release, "verify", verify)
    assert hk.apply(rh.v4) == "applied"
    assert bytes.fromhex(hk.spawns()[0]["stdin"]) == _frame(data, sig)
    assert (rh.sdir / (rh.v4.image_id.split(":")[1] + ".json")).read_bytes() != data
    assert "--statement" not in hk.spawns()[0]["args"]


def test_h14_the_ecr_sources_test_statement_hands_over_the_blobs_bytes(rh, hk):
    _ecr(rh)
    data, sig = rh.sign(rh.statement(rh.v4, 1, True, companions=[hk.digest]))
    rh.h.docker.pullable[_tag_ref("test-0001")] = statement_image({"statement.json": data, "statement.sig": sig})
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert bytes.fromhex(hk.spawns()[0]["stdin"]) == _frame(data, sig)
    assert hk.status()["result"] == "applied"


def test_h15_the_push_gets_ota_lites_own_markers_proc_and_sys_net(rh, hk):
    """The push's gate reads ota-lite's own measurement and armed markers, /proc and
    /sys/class/net; the gate itself is the push's (its lockstep)."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.arg("--measurement") == os.path.abspath(str(rh.measurement)) and hk.arg("--armed") == os.path.abspath(str(rh.armed))
    assert hk.arg("--proc") == os.path.abspath(str(hk.proc)) and hk.arg("--sys-net") == os.path.abspath(str(hk.sys_net))


def test_h16_a_status_write_that_fails_makes_no_push(rh, hk, ota, monkeypatch):
    def fail(*a: Any, **kw: Any) -> Any:
        raise OSError(30, "Read-only file system")
    monkeypatch.setattr(ota.lite, "write_status", fail)
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert [e for e in rh.h.log() if e["event"] == "status-error"]
    assert hk.spawns() == [] and not hk.has_status()


def test_h17_reprocess_of_a_refused_record_while_another_image_runs_pushes_once(rh, hk):
    assert rh.apply(rh.h.v1) == "applied"
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    rh.armed.unlink()
    assert hk.apply(rh.v4) == "refused"
    rh.armed.write_bytes(b"")
    assert base.ota_reprocess(rh.h)
    assert hk.poll() == "applied"
    assert hk.status()["result"] == "applied"
    assert [e["event"] for e in hk.events()] == ["pi5"] and len(hk.spawns()) == 1


def test_h18_the_installed_statement_named_again_after_a_switch_away_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=3, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.apply(rh.h.v1) == "applied"
    assert hk.apply(rh.v4) == "applied"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v4.image_id
    assert len(hk.spawns()) == 1 and [e["event"] for e in hk.events()] == ["pi5"]


def test_h4_a_record_naming_the_running_image_after_a_push_in_one_updater_makes_no_push(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    u = rh.updater(**hk.kw())
    rh.h.spool(rh.v4.image_id)
    assert u.poll_once() == "applied"
    rh.put(rh.v4, seq=5, companions=[hk.digest])
    assert base.ota_reprocess(rh.h)
    assert u.poll_once() == "applied"
    assert len(hk.spawns()) == 1 and [e["event"] for e in hk.events()] == ["pi5"]


def test_h18_the_ecr_installed_entry_named_again_after_a_switch_away_makes_no_push(rh, hk):
    ref = _ecr(rh)
    data, sig = rh.sign(rh.statement(rh.v4, seq=1, companions=[hk.digest]))
    rh.h.docker.pullable[ref] = statement_image({"statement.json": data, "statement.sig": sig})
    hk.write()
    u = rh.updater(**hk.kw())

    def step(img: Any) -> Optional[str]:
        rh.h.spool(img.image_id)
        return u.poll_once()
    assert step(rh.v4) == "applied"
    assert step(rh.h.v1) == "applied"
    assert step(rh.v4) == "applied"
    assert rh.h.docker.containers["sdv-ota-app"].image_id == rh.v4.image_id
    assert len(hk.spawns()) == 1 and [e["event"] for e in hk.events()] == ["pi5"]


def test_two_pushes_by_one_updater_leave_no_lock_and_no_descriptor(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    hk.write()
    u = rh.updater(**hk.kw())
    before = len(os.listdir("/proc/self/fd"))
    for img in (rh.v4, rh.v5):
        rh.h.spool(img.image_id)
        assert u.poll_once() == "applied"
        os.close(p5._import("ota_pi5").take_lock(rh.h.state))      # no lock is held by the hook
    assert len(os.listdir("/proc/self/fd")) <= before            # the binary's descriptor is closed after each spawn
    assert [(e["event"], e["image_id"], e["result"]) for e in hk.events()] == [
        ("pi5", rh.v4.image_id, "applied"), ("pi5", rh.v5.image_id, "applied")]


def test_the_hook_hands_ota_lites_docker_prefix_and_ip_to_the_push(rh, hk):
    """Docker resolved to its absolute path, its other words as repeated --docker-word; ip ota-lite's."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    alt_ip = hk.bin / "ip-alt"
    Hook.tool(alt_ip)
    rh.h.docker.prefix = [str(hk.bin / "docker"), "--context", "x"]
    u = rh.updater(proc=hk.proc, ip=str(alt_ip), sys_net=hk.sys_net)
    rh.h.spool(rh.v4.image_id)
    assert u.poll_once() == "applied"
    a = hk.spawns()[0]["args"]
    i = a.index("--docker")
    assert a[i:i + 6] == ["--docker", str(hk.bin / "docker"), "--docker-word", "--context", "--docker-word", "x"]
    assert hk.arg("--ip") == str(alt_ip)


# --- the hand-over's own rules (F1-F8) ----------------------------------------------------------------------------

def test_f1_an_over_long_frame_the_push_stops_reading_is_read_by_its_exit_not_a_broken_pipe(hk, ota):
    """A push that exits without reading (its frame refusal) leaves the hook's write broken; the hook maps the
    exit (2: refused at handover), never raises."""
    hk.behave(**{"no-read": True, "exit": 2, "status": False})
    fd = ota.lite.pi5_binary(str(hk.push), hk.pin(), hk.rh.h.home)
    try:
        got = ota.lite.pi5_spawn(fd, ["push-verified", "--state", str(hk.rh.h.state)], b"x" * (4 << 20), str(hk.rh.h.state), 30.0)
    finally:
        os.close(fd)
    assert got == ("exit", 2, "")
    assert ota.lite.pi5_outcome(*got, hk.rh.h.state, "x")["step"] == "handover"


@contextlib.contextmanager
def _deadline(seconds: float) -> Any:
    """A call that blocks for ever is a failure of the test, not a hang of the run: SIGALRM raises in the main thread."""
    def fire(signum: int, frame: Any) -> None:
        raise AssertionError("blocked for more than %s s" % seconds)
    old = signal.signal(signal.SIGALRM, fire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@pytest.mark.parametrize("what", ["a link", "a directory", "absent", "group-writable", "other-writable", "another sha256",
                                  "another owner", "a fifo"])
def test_f2_to_f6_a_push_binary_that_fails_its_check_is_refused_at_pi5_binary_with_no_spawn(rh, hk, ota, monkeypatch, what):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    sec = hk.section()
    if what == "a fifo":                                       # an open that waits for a writer never reaches the check
        fifo = hk.bin / "push-fifo"
        os.mkfifo(str(fifo))
        sec["push"] = str(fifo)
    elif what == "a link":
        link = hk.bin / "push-link"
        link.symlink_to(hk.push)
        sec["push"] = str(link)
    elif what == "a directory":
        sec["push"] = str(hk.bin)
    elif what == "absent":
        sec["push"] = str(hk.bin / "nothing")
    elif what in ("group-writable", "other-writable"):
        os.chmod(str(hk.push), 0o775 if what == "group-writable" else 0o757)
    elif what == "another sha256":
        sec["push_sha256"] = "d" * 64
    else:
        me = os.getuid()
        if me == 0:
            pytest.skip("root owns the stand-in: owned by root passes")
        monkeypatch.setattr(ota.lite.os, "getuid", lambda: 0)
        monkeypatch.setattr(ota.lite, "pi5_login", lambda home: me + 1)
    hk.write(sec)
    with _deadline(20.0):
        assert hk.apply(rh.v4) == "applied"
    assert hk.spawns() == [] and not hk.has_status()
    ev = hk.events()
    assert [(e["event"], e["result"], e["step"]) for e in ev] == [("pi5", "refused", "pi5-binary")]
    _three_keys(rh, "applied")


def test_f5_the_binary_run_is_the_descriptor_hashed_not_a_path_read_again(hk, ota):
    """The spawn executes /proc/self/fd/N: a file put at the path after the check is not what runs."""
    fd = ota.lite.pi5_binary(str(hk.push), hk.pin(), hk.rh.h.home)
    try:
        os.unlink(str(hk.push))                                # the path now names another file; the descriptor, none
        hk.push.write_bytes(b"#!/bin/sh\nexit 9\n")
        os.chmod(str(hk.push), 0o755)
        st = hk.rh.h.state
        got = ota.lite.pi5_spawn(fd, ["push-verified", "--state", str(st)], _frame(b'{"image_id":"x","companions":["y"]}', b"s" * 64),
                                 str(st), 30.0)
    finally:
        os.close(fd)
    assert got == ("exit", 0, "") and len(hk.spawns()) == 1


def test_f3_the_deploy_login_is_the_owner_of_the_updaters_home(tmp_path, ota):
    """A home that cannot be read names no login (-1 is no uid): then root's and this process's own file only."""
    assert ota.lite.pi5_login(str(tmp_path)) == tmp_path.stat().st_uid
    assert ota.lite.pi5_login(str(tmp_path / "absent")) == -1


@pytest.mark.parametrize("missing", ["docker", "ip", "orin-adb"])
def test_f7_a_tool_not_found_is_refused_at_pi5_binary_with_no_spawn(rh, hk, missing):
    """Docker, ip and adb resolved to absolute paths before the spawn; one not found is refused, no spawn."""
    (hk.bin / missing).unlink()
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.spawns() == []
    assert [(e["event"], e["result"], e["step"]) for e in hk.events()] == [("pi5", "refused", "pi5-binary")]


def test_f7_a_tool_that_resolves_to_a_relative_path_is_refused_at_pi5_binary_with_no_spawn(rh, hk, ota, monkeypatch):
    """A PATH entry that is no absolute directory gives which() a relative path ("bin/ip"); no argument of the push
    is one. Only the hook's lookup of `ip` is answered so (the rest of the run finds openssl and the others as before)."""
    real = shutil.which
    monkeypatch.setattr(ota.lite.shutil, "which", lambda name, *a, **kw: "bin/ip" if name == "ip" else real(name, *a, **kw))
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    u = rh.updater(proc=hk.proc, ip="ip", sys_net=hk.sys_net, kuksa=hk.kuksa)
    rh.h.spool(rh.v4.image_id)
    assert u.poll_once() == "applied"
    assert hk.spawns() == []
    assert [(e["event"], e["result"], e["step"]) for e in hk.events()] == [("pi5", "refused", "pi5-binary")]


def test_f7_an_unset_adb_image_pin_leaves_the_option_out_and_the_push_refuses_at_device(rh, hk, ota, monkeypatch):
    """No pin, no --adb-image (never an empty value, never an error of the hook)."""
    ai = p5._import("ota_pi5").vhal_orin().ai

    def unset(*a: Any, **kw: Any) -> Any:
        raise ai.PinError("the pin is unset")
    monkeypatch.setattr(ai, "image_pin", unset)
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    [s] = hk.spawns()
    assert "--adb-image" not in s["args"]
    assert [(e["event"], e["result"]) for e in hk.events()] == [("pi5", "applied")]


def test_f8_the_pushs_standard_output_goes_to_dev_null(rh, hk):
    """The push's one line is on stderr; what it prints on stdout reaches no log and no descriptor of this process."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert hk.spawns()[0]["stdout"] == "/dev/null"


def test_f8_at_the_bound_the_group_gets_sigterm_then_sigkill_and_it_is_a_timeout(rh, hk):
    """The push ignores SIGTERM and has a child in its group: both are gone after the bound and the grace."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(**{"ignore-term": True, "child": True, "sleep": 60})
    u = rh.updater(pi5_bound=1.0, **hk.kw())
    rh.h.spool(rh.v4.image_id)
    t0 = time.monotonic()
    assert u.poll_once() == "applied"
    assert time.monotonic() - t0 < 50
    assert [(e["event"], e.get("error")) for e in hk.events()] == [("pi5-error", "timeout")]
    child = hk.spawns()[0]["child"]
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        try:
            if os.waitpid(child, os.WNOHANG) != (0, 0):
                break
        except ChildProcessError:
            pass
        time.sleep(0.1)
    else:
        raise AssertionError("the push's child outlived the bound")


def test_f8_a_push_that_ends_within_the_grace_after_sigterm_is_not_killed(rh, hk):
    """At the bound the group gets SIGTERM and the grace first: a push that tidies up then (here it writes a file half
    a second later) finishes, and no SIGKILL cuts it short. The record still reads timeout."""
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    marker = hk.bin / "tidied-up"
    hk.behave(**{"term-marker": str(marker), "sleep": 60})
    u = rh.updater(pi5_bound=2.0, **hk.kw())
    rh.h.spool(rh.v4.image_id)
    t0 = time.monotonic()
    assert u.poll_once() == "applied"
    assert marker.exists() and marker.read_text(encoding="ascii") == "tidied up"
    assert time.monotonic() - t0 < 2.0 + 10.0                   # ended by itself, before the grace's end
    assert [(e["event"], e.get("error")) for e in hk.events()] == [("pi5-error", "timeout")]


def test_f8_the_bound_is_at_least_the_sum_of_the_pushs_own_bounds(ota):
    """Every step of ota_pi5.py's order at its own bound, for a payload of MAX_FILES files and MAX_ROWS rows, with
    an earlier trial to roll back first and a confirmation that ends in a rollback: the hook never cuts a push whose every
    step keeps its bound."""
    p, pl = p5._import("ota_pi5"), p5._import("pi5_payload")
    files, rows = pl.MAX_FILES, pl.MAX_ROWS
    call, poll = p.ADB_CALL_S, p.CONFIRM_POLL_S
    [rpc] = re.findall(r"(?m)^RPC_TIMEOUT_S = ([\d.]+)", (REPO / "sdv" / "ota" / "ota_kuksa.py").read_text(encoding="utf-8"))
    wait = ota.lite.STANDSTILL_S
    readings = (wait + 1) * max(len(leaves) for leaves in ota.lite.PARKED.values())
    assert readings == 44
    gate = wait + readings * float(rpc) + p.QUERY_S                     # the slowest rule of `parked`, docker ps
    server = 3 * p.QUERY_S                                       # find_server's two docker calls, the route
    device = (3 + p.ROOT_CONNECT_TRIES + 1) * call + (p.ROOT_CONNECT_TRIES - 1) * p.ROOT_CONNECT_GAP_S + p.ROOT_WAIT_S
    order = call                                                 # the Pi 5's record of the highest accepted statement
    wait_exec = p.CONFIRM_S + poll + call                        # its last poll starts within the bound and the gap
    pending = 4 * call + wait_exec
    write = 4 * call + (3 + files) * p.ADB_PUSH_S                # current, previous, its removal, the emptied slot; the files
    verify = (1 + rows) * call
    trial = 3 * call + p.CONFIRM_S + poll + 2 * call + call      # activate, the marker, the restart; the polls; confirm
    state = 3 * call                                             # what became of the trial: id -u, pending, current
    rollback = state + call + state + 2 * call + call            # it between two reads; reset, restart; failed()'s get-state
    total = gate + server + device + order + wait_exec + pending + write + verify + trial + rollback
    assert total <= ota.lite.PI5_PUSH_BOUND_S <= 1.25 * total


def test_f8_the_frame_is_the_header_the_statement_and_the_signature(ota):
    data, sig = b'{"a":1}', bytes(range(64))
    assert ota.lite.pi5_frame(data, sig) == _frame(data, sig)
    assert ota.lite.pi5_frame(data, sig).split(b"\n", 1)[0] == b"sdv-ota-pi5-handover/1 7 64 " + hashlib.sha256(data).hexdigest().encode()


def test_f8_the_exit_mapping(tmp_path, ota):
    ours, other = "sha256:" + "a" * 64, "sha256:" + "b" * 64

    def m(how: str, code: int, state: Path) -> Any:
        return ota.lite.pi5_outcome(how, code, "", state, ours)
    assert m("exit", 0, tmp_path) == {"result": "applied"}
    assert m("exit", 1, tmp_path) == {"error": "no-status"}
    for image, result, want in (
            (ours, "rolled-back", {"result": "rolled-back"}), (ours, "refused", {"result": "refused"}),
            (ours, "unreachable", {"result": "unreachable"}), (None, "refused", {"result": "refused"}),   # before the statement
            # what no push that exits 1 writes for this record: applied, another push's, a late result with no image
            (ours, "applied", {"error": "no-status"}), (other, "refused", {"error": "no-status"}),
            (None, "rolled-back", {"error": "no-status"}), (ours, "bogus", {"error": "no-status"})):
        (tmp_path / "pi5-status.json").write_text(json.dumps({"image_id": image, "payload": None, "result": result}))
        assert m("exit", 1, tmp_path) == want, (image, result)
    for body in (b'{"result":"refused"}', b'["refused"]', b"x", b"\xff"):
        (tmp_path / "pi5-status.json").write_bytes(body)
        assert m("exit", 1, tmp_path) == {"error": "no-status"}, body
    assert m("exit", 2, tmp_path)["step"] == "handover"
    assert m("exit", 3, tmp_path) == {"result": "refused", "step": "lock",
                                      "reason": "the push was refused at its lock ota-pi5.lock or at the earlier "
                                                "pi5-status.json, which stands (ota-pi5.jsonl names an unusable one)"}
    assert m("exit", 4, tmp_path) == {"error": "exit-4"} and m("exit", 124, tmp_path) == {"error": "exit-124"}
    assert m("signal", 15, tmp_path) == {"error": "signal-15"} and m("timeout", 0, tmp_path) == {"error": "timeout"}


def test_the_hooks_inputs_reach_the_command_line(ota):
    """--ip and --sys-net on run, reconcile and unit start."""
    p = ota.lite.build_parser()
    for argv in (["run"], ["reconcile"], ["unit", "start"]):
        a = p.parse_args(argv + ["--manifest", "m.json", "--host-role", "orin", "--arch", "arm64", "--state", "s"])
        assert (a.ip, a.sys_net) == ("ip", "/sys/class/net")
        a = p.parse_args(argv + ["--manifest", "m.json", "--host-role", "orin", "--arch", "arm64", "--state", "s",
                                 "--ip", "/usr/sbin/ip", "--sys-net", "/tmp/net"])
        assert (a.ip, a.sys_net) == ("/usr/sbin/ip", "/tmp/net")


def test_run_hands_its_ip_and_sys_net_to_the_updater(rh, ota, monkeypatch):
    """The --ip and --sys-net options reach the Updater (whose hook hands them to the push) from run's command line,
    not only the parser."""
    seen: Dict[str, Any] = {}

    class Seen(Exception):
        pass

    def spy(*a: Any, **kw: Any) -> Any:
        seen.update(ip=kw.get("ip"), sys_net=kw.get("sys_net"))
        raise Seen()
    monkeypatch.setattr(ota.lite, "Updater", spy)
    with pytest.raises(Seen):
        ota.lite.main(["run", "--once"] + _unit_args(rh.h, "pc")[2:] + ["--ip", "/opt/stand-in/ip", "--sys-net",
                                                                    "/opt/stand-in/net"], docker=rh.h.docker)
    assert seen == {"ip": "/opt/stand-in/ip", "sys_net": "/opt/stand-in/net"}


def test_unit_start_hands_the_unit_its_ip_and_sys_net(host, ota, tmp_path):
    """`unit start`'s --ip and --sys-net reach the unit's `run` line (the sys-net as an absolute path)."""
    r = base.Runner(["inactive", "active"])
    sys_net = tmp_path / "sys-net"
    assert ota.lite.main(base._unit_args(host, "pc") + ["--ip", "/usr/sbin/ip", "--sys-net", str(sys_net)], runner=r) == 0
    run = r.cmds[5]
    assert run[:3] == ["sudo", "-n", "systemd-run"]
    assert run[run.index("--ip") + 1] == "/usr/sbin/ip"
    assert run[run.index("--sys-net") + 1] == os.path.abspath(str(sys_net))


def test_the_gate_is_a_module_function_the_updater_calls(rh, ota, monkeypatch):
    seen: List[Any] = []
    real = ota.lite.gate_armed_and_parked

    def spy(armed_marker: Any, *rest: Any) -> None:
        seen.append(str(armed_marker))
        real(armed_marker, *rest)
    monkeypatch.setattr(ota.lite, "gate_armed_and_parked", spy)
    assert rh.apply(rh.h.v2) == "applied"
    assert seen == [str(rh.armed)] * 2                   # before the pull, and again before the stop


# --- the rule of parked --------------------------------------------------------------------------------------------

LEAVES = ("Vehicle.Speed", "Vehicle.Powertrain.Transmission.CurrentGear", "Vehicle.DualVm.DriveState.Engagement",
          "Vehicle.Powertrain.Transmission.IsParkLockEngaged", "Vehicle.Chassis.ParkingBrake.IsEngaged")


class Car:
    """A source whose leaves are given for each second since it was made, the last second's for ever; every read of a leaf is kept."""

    def __init__(self, *seconds: Tuple[Any, ...]) -> None:
        self.seconds, self.t, self.asked = seconds, 0.0, []             # type: ignore[var-annotated]

    def read(self, paths: Sequence[str]) -> Dict[str, Any]:
        marks = {p: None for p in paths if p not in LEAVES}             # nobody wrote a mark of the park values
        paths = [p for p in paths if p in LEAVES]
        self.asked += [(int(self.t), LEAVES.index(p)) for p in paths]
        now = self.seconds[min(int(self.t), len(self.seconds) - 1)]
        if isinstance(now[LEAVES.index(paths[0])], Exception):
            raise now[LEAVES.index(paths[0])]
        return dict(marks, **{p: now[LEAVES.index(p)] for p in paths})

    def sleep(self, s: float) -> None:
        self.t += s


STILL = (0.0, 0, 0)
HELD = (0.0, 0, 0, True, True)
RULES = {"speed": (0,), "standstill": (0, 1), "secured": (0, 1, 2), "held": (0, 3, 4, 2)}


@pytest.mark.parametrize("rule, seconds, want, took", [
    ("speed", [(0.0, 1, 1)], None, 0),                                              # today's rule: a car in a queue is parked
    ("standstill", [STILL], None, 10), ("secured", [STILL], None, 10),
    ("standstill", [(0.0, 0, 1)], None, 10), ("secured", [(0.0, 0, 1)], 2, 0),        # the automation holds the car
    ("secured", [(0.0, 0, 2)], 2, 0), ("secured", [(0.0, 0, None)], 2, 0),            # a request; not known
    ("standstill", [(0.0, 1, 0)], 1, 0), ("standstill", [(0.0, -1, 0)], 1, 0), ("standstill", [(0.0, None, 0)], 1, 0),
    ("standstill", [(0.1, 0, 0)], 0, 0), ("secured", [(None, 0, 0)], 0, 0), ("secured", [(0.0, 0, ota_error := RuntimeError("down"))], 2, 0),
    ("standstill", [STILL] * 10 + [(0.1, 0, 0)], 0, 10), ("standstill", [STILL] * 4 + [(0.0, 1, 0), STILL], 1, 4),
    ("secured", [STILL] * 9 + [(0.0, 0, 1), STILL], 2, 9), ("secured", [STILL] * 11 + [(9.0, 1, 1)], None, 10),
    ("held", [HELD], None, 10), ("held", [(0.0, 0, 0, False, True)], 3, 0), ("held", [(0.0, 0, 0, None, True)], 3, 0),  # neutral
    ("held", [(0.0, 0, 0, 1, True)], 3, 0), ("held", [(0.0, 0, 0, 0, 0)], 3, 0), ("held", [(0.0, 0, 0, True, False)], 4, 0),
    ("held", [(0.0, 0, 0, True, None)], 4, 0), ("held", [(0.0, 0, 1, True, True)], 2, 0), ("held", [(0.0, 0, None, True, True)], 2, 0),
    ("held", [(0.1, 0, 0, True, True)], 0, 0), ("held", [(None, 0, 0, True, True)], 0, 0), ("held", [(False, 0, 0, True, True)], 0, 0),
    ("held", [HELD] * 10 + [(0.0, 0, 0, True, False)], 4, 10), ("held", [HELD] * 3 + [(0.0, 0, 0, False, True), HELD], 3, 3),
])
def test_the_rule_of_parked(ota, rule, seconds, want, took):
    """`want`: the leaf that is not as in a parked car, None for parked; `took`: the seconds until the answer."""
    car, lines = Car(*seconds), []
    got = ota.lite.is_parked(lambda: car, lambda event, **f: lines.append((event, f)), rule, car.sleep)
    assert (got, car.t) == (want is None, took)
    said = {"parked": got} if rule == "speed" else {"parked": True, "rule": rule} if got else {"parked": False, "rule": rule, "leaf": LEAVES[want]}
    assert lines[-1] == ("parked", said) and (len(lines) == 2) == any(ota_error in s for s in seconds)
    if got:
        assert car.asked == [(s, leaf) for s in range(took + 1) for leaf in RULES[rule]]
    assert ota.lite.PARKED[rule] == tuple(LEAVES[i] for i in RULES[rule]) and ota.lite.STANDSTILL_S == 10 and set(RULES) == set(ota.lite.PARKED)


def test_the_manifest_names_the_rule_and_the_updater_holds_it(rh, ota, monkeypatch):
    asked: List[Any] = []
    monkeypatch.setattr(ota.lite, "is_parked", lambda source_now, log, rule, sleep, seconds, _bench: asked.append((rule, sleep, seconds)) or True)
    for img, rule in ((rh.v4, None), (rh.v5, "speed"), (rh.v6, "secured")):
        rh.write(section=dict(rh.section(), **({} if rule is None else {"parked": rule})))
        rh.put(img, seq=len(asked) + 1)
        u = rh.updater()
        rh.h.spool(img.image_id)
        assert u.poll_once() == "applied"
        assert asked[-4:] == [(rule or "speed", u.sleep, s) for s in (ota.lite.STANDSTILL_S,) * 2 + (0, 0)], \
            "before the pull, again before the stop, and one look on each side of the stop"
    assert len(asked) == 12
    for bad in ("Speed", "", True, None):
        rh.write(section=dict(rh.section(), parked=bad))
        with pytest.raises(Exception, match="ota"):
            rh.updater()


@pytest.mark.parametrize("engaged, result", [(0, "applied"), (1, "refused")])
def test_a_secured_switch_is_refused_while_the_automation_has_the_car(rh, monkeypatch, engaged, result):
    rh.write(section=dict(rh.section(), parked="secured"))
    rh.put(rh.v4)
    plain = type(rh.h.source).read
    monkeypatch.setattr(type(rh.h.source), "read", lambda self, paths: {LEAVES[1]: 0} if list(paths) == [LEAVES[1]]
                        else {LEAVES[2]: engaged} if list(paths) == [LEAVES[2]] else plain(self, paths))
    assert rh.apply(rh.v4) == result
    assert refusals(rh.h) == ([] if engaged == 0 else [("may-run", "the vehicle is not parked")])


# --- the hook and the real push (H1-H18 over the C++ binary) --------------------

otapi5, push_broker = p5.otapi5, p5.push_broker           # the fixtures of test_sdv_ota_pi5.py

WRAPPER = r'''#!%s -I
import json, os, socket, sys
rec, sock, binary = %r, %r, %r
data = sys.stdin.buffer.read()
entry = {"argv0": sys.argv[0], "args": sys.argv[1:], "cwd": os.getcwd(), "env": dict(os.environ), "stdin": data.hex(),
         "own_group": os.getpgrp() == os.getpid(), "pid": os.getpid(), "fds": sorted(int(f) for f in os.listdir("/proc/self/fd"))}
with open(rec, "a") as f:
    f.write(json.dumps(entry) + "\n")
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sock)
assert s.recv(1) == b"k"
m = os.memfd_create("frame")
os.write(m, data)
os.lseek(m, 0, 0)
os.dup2(m, 0)
os.set_inheritable(s.fileno(), True)
os.execve(binary, [binary] + sys.argv[1:], dict(os.environ, SDVCPP_CLOCK_FD=str(s.fileno())))
'''


class BinHook(Hook):
    """Hook, its push the sdv-ota-pi5-test binary itself behind a wrapper (which records the spawn as the stand-in does and
    gives the binary the test's clock): the binary's adb, docker and ip are test_sdv_ota_pi5.py's fakes. `behave` sets
    the world up so that the binary ends as the stand-in was told to."""

    def __init__(self, rh: Rel, binary: Path, broker: Any) -> None:
        super().__init__(rh)
        self.clock = p5.Clock()
        self.fake = p5.Fake(self.clock)
        self.tools = p5.Tools(self.bin, self.run_tool)
        self.broker = broker
        self.kuksa = broker.set(p5.Speed, p5._wall(self.clock))
        self.held: List[int] = []
        self.hold = False
        self.starts: List[bytes] = []
        path = p5._abstract()
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(path)
        self.sock.listen(4)
        threading.Thread(target=self._serve, daemon=True).start()
        self.push.write_text(WRAPPER % (sys.executable, str(self.rec), path, str(binary)), encoding="utf-8")

    def run_tool(self, argv: Sequence[str], timeout: float, data: Optional[bytes] = None) -> Tuple[int, str, str]:
        a = list(argv)
        if a[0] == p5.DOCKER and a[1:3] == ["--context", "x"]:
            a = a[:1] + a[3:]
        return self.fake(a, timeout, data)

    def _serve(self) -> None:
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            if self.hold:
                with contextlib.suppress(BlockingIOError):      # the test itself holds it
                    self.held.append(p5._hold(self.rh.h.state / "ota-pi5.lock"))
            c.sendall(b"k")
            p5.answer_clock(c, self.clock, self.clock.sleep)

    def release(self) -> None:
        while self.held:
            os.close(self.held.pop())
        self.hold = False

    def behave(self, **b: Any) -> None:
        dev, state = self.fake.dev, self.rh.h.state
        if b.get("kill"):
            self.fake.on_first_adb = lambda: os.kill(self.spawns()[-1]["pid"], b["kill"])
        elif b.get("exit") == 1:
            (state / ".pi5-status.json.tmp").mkdir()
        elif b.get("exit") == 2:
            self.kuksa = "no target"
        elif b.get("exit") == 3:
            self.hold = True
        elif b.get("result") == "unreachable":
            dev.reachable = False
        elif b.get("result") == "rolled-back":
            dev.marker_after_restart = "0"
        else:
            assert b == {"result": "refused"}, b
            dev.root = False

    def close(self) -> None:
        self.release()
        self.tools.close()
        self.sock.shutdown(socket.SHUT_RDWR)
        self.sock.close()


@pytest.fixture
def bk(rh: Rel, monkeypatch: Any, otapi5: Any, push_broker: Any) -> Iterator[BinHook]:
    p5.pin_adb_image(monkeypatch, p5._import("ota_pi5"))
    b = BinHook(rh, otapi5["sdv-ota-pi5-test"], push_broker)
    yield b
    b.close()
    if b.tools.errors:
        raise b.tools.errors[0]


def _hook_cases() -> List[Any]:
    """(test, parameters) for H1-H18 and the hook's other whole-record tests; an exit 7 is no exit the binary has."""
    out = []
    for name, f in list(globals().items()):
        if not (name.startswith("test_h") and "hk" in inspect.signature(f).parameters) and name not in (
                "test_two_pushes_by_one_updater_leave_no_lock_and_no_descriptor",
                "test_the_hook_hands_ota_lites_docker_prefix_and_ip_to_the_push"):
            continue
        rows: List[Tuple[str, Dict[str, Any]]] = [("", {})]
        for m in getattr(f, "pytestmark", []):
            if m.name == "parametrize":
                names = [n.strip() for n in m.args[0].split(",")]
                values = [(v,) if len(names) == 1 else tuple(v) for v in m.args[1]]
                rows = [("-" + i, dict(zip(names, v))) for i, v in zip(m.kwargs.get("ids") or [v[0] for v in values], values)
                        if i != "exit-7"]
        out += [pytest.param(name, kw, id=name[len("test_"):] + rid) for rid, kw in rows]
    return out


@pytest.mark.parametrize("name,params", _hook_cases())
def test_cppc_the_hook_over_the_real_push(name, params, bk, rh, ota, monkeypatch):
    """Each H test again, the push the C++ binary: the same asserts, and on the device exactly the bytes of the frames
    whose push was applied."""
    f = globals()[name]
    have = {"rh": rh, "hk": bk, "ota": ota, "monkeypatch": monkeypatch}
    if params.get("rule") in ("standstill", "secured"):         # ten seconds of a car that stands, a new value each second
        still = p5.Speed()
        still.seconds = {p5.SPEED: [("float", 0.0)], p5.GEAR: [("int32", 0)], p5.ENGAGED: [("uint32", 0)]}
        bk.broker.set(lambda: still, p5._wall(bk.clock))
    f(**{k: params[k] if k in params else have[k] for k in inspect.signature(f).parameters})
    applied = [e for e in bk.events() if e.get("result") == "applied"]
    dev = bk.fake.dev
    if applied:
        files = dev.files[dev.links["current"]]
        assert files["statement.json"] + files["statement.sig"] == bytes.fromhex(bk.spawns()[-1]["stdin"]).split(b"\n", 1)[1]
    elif all(e.get("result") in ("refused", "unreachable") for e in bk.events()):
        assert dev.files == {"a": {}, "b": {}}


def test_cppc_f2_a_statement_file_replaced_after_ota_lite_read_it_never_reaches_the_device(rh, bk, ota, monkeypatch):
    """F2 (H13 on the binary): the device gets the bytes ota-lite verified, whatever the file reads by then."""
    data, sig = rh.put(rh.v4, seq=1, companions=[bk.digest])
    bk.write()
    real = ota.lite.pi5_spawn

    def replaced(*a: Any, **kw: Any) -> Any:
        rh.put(rh.v4, seq=1, companions=[bk.digest], allowed_scenarios=[S42])
        return real(*a, **kw)
    monkeypatch.setattr(ota.lite, "pi5_spawn", replaced)
    assert bk.apply(rh.v4) == "applied"
    assert (rh.sdir / (rh.v4.image_id.split(":")[1] + ".json")).read_bytes() != data
    files = bk.fake.dev.files[bk.fake.dev.links["current"]]
    assert files["statement.json"] == data and files["statement.sig"] == sig
    assert bk.status() == {"image_id": rh.v4.image_id, "payload": bk.digest, "result": "applied"}


@pytest.mark.parametrize("what", ["link", "fifo", "status"])
def test_cppc_h_a_push_refused_before_the_earlier_status_is_removed_never_reads_as_that_status(rh, bk, what):
    """The earlier push was applied and its pi5-status.json stands; this one is refused at the lock (or cannot remove the
    file): refused at lock, never the earlier push's applied."""
    earlier = b'{"image_id":null,"payload":null,"result":"applied"}'
    status, lock = rh.h.state / "pi5-status.json", rh.h.state / "ota-pi5.lock"
    status.write_bytes(earlier)
    if what == "link":
        (bk.bin / "elsewhere").write_bytes(b"")
        lock.symlink_to(bk.bin / "elsewhere")
    elif what == "fifo":
        os.mkfifo(str(lock))
    else:
        status.unlink()
        status.mkdir()
    rh.put(rh.v4, seq=1, companions=[bk.digest])
    bk.write()
    assert bk.apply(rh.v4) == "applied"
    assert [(e["event"], e["result"], e["step"]) for e in bk.events()] == [("pi5", "refused", "lock")]
    assert status.is_dir() if what == "status" else status.read_bytes() == earlier
    assert [e["step"] for e in bk.pi5_log() if e["event"] == "refused"] == ["lock"] and bk.fake.calls == []
    _three_keys(rh, "applied")


@pytest.mark.parametrize("what,step", [("no directory", "payload"), ("another digest", "payload"), ("a running sink", "may-run"),
                                       ("a measurement marked after the switch", "may-run"), ("no armed marker", "may-run"),
                                       ("a group-readable serial file", "serial")])
def test_cppc_h8_h15_the_binary_refuses_at_its_own_step_with_no_adb_call(rh, bk, ota, monkeypatch, what, step):
    """H8, H15 and H15b on the binary: what the push checks itself, with what the hook handed it."""
    companion = bk.digest
    if what == "no directory":
        companion = "sha256:" + "7" * 64
    elif what == "another digest":
        companion = "sha256:" + "7" * 64
        shutil.copytree(str(bk.dir), str(bk.payloads / ("7" * 64)))
    elif what == "a running sink":
        (bk.proc / "4242").mkdir()
        (bk.proc / "4242" / "cmdline").write_bytes(b"python3\0vhal_sink.py\0")
    elif what == "a group-readable serial file":
        os.chmod(str(bk.serial), 0o640)
    rh.put(rh.v4, seq=1, companions=[companion])
    bk.write()
    real = ota.lite.pi5_spawn

    def after_the_switch(*a: Any, **kw: Any) -> Any:
        if what == "a measurement marked after the switch":
            rh.measurement.write_bytes(b"")
        elif what == "no armed marker":
            rh.armed.unlink()
        return real(*a, **kw)
    monkeypatch.setattr(ota.lite, "pi5_spawn", after_the_switch)
    assert bk.apply(rh.v4) == "applied"
    assert [(e["event"], e["result"]) for e in bk.events()] == [("pi5", "refused")]
    assert bk.status()["result"] == "refused"
    assert [e["step"] for e in bk.pi5_log() if e["event"] == "refused"] == [step]
    assert bk.fake.adb_rest() == []
    _three_keys(rh, "applied")


def test_cppc_the_deployed_binary_run_from_its_descriptor_applies(rh, bk, otapi5):
    """The binary as it is deployed (its own clock, no wrapper), pinned by its sha256 and run by the hook."""
    bk.push.write_bytes(otapi5["sdv-ota-pi5"].read_bytes())
    bk.broker.set(p5.Speed, None)
    rh.put(rh.v4, seq=1, companions=[bk.digest])
    bk.write()
    assert bk.apply(rh.v4) == "applied"
    assert [(e["event"], e["result"]) for e in bk.events()] == [("pi5", "applied")]
    assert bk.status() == {"image_id": rh.v4.image_id, "payload": bk.digest, "result": "applied"}
    assert bk.fake.dev.links["current"] == "a" and bk.fake.dev.pending is None


def _running(needle: str) -> List[int]:
    out = []
    for d in os.listdir("/proc"):
        if d.isdigit():
            with contextlib.suppress(OSError):
                if needle.encode() in Path("/proc", d, "cmdline").read_bytes():
                    out.append(int(d))
    return out


@pytest.mark.parametrize("how", ["bound", "killed"])
def test_cppc_f8_no_tool_of_the_push_outlives_it(rh, bk, how):
    """F6 over the binary: it runs each tool in a process group of its own, so the end of the push's group
    leaves the adb call it was in; at the hook's bound, or when the push itself is killed, that call is gone too."""
    rh.put(rh.v4, seq=1, companions=[bk.digest])
    bk.write()
    gate, reached = threading.Event(), threading.Event()

    def hang() -> None:
        reached.set()
        if how == "killed":
            os.kill(bk.spawns()[-1]["pid"], 9)
        gate.wait(60)
    bk.fake.on_first_adb = hang
    u = rh.updater(pi5_bound=8.0 if how == "bound" else 50.0, **bk.kw())
    rh.h.spool(rh.v4.image_id)
    try:
        assert u.poll_once() == "applied"
        assert reached.is_set(), "the push never reached its first adb call"
        assert [(e["event"], e["error"]) for e in bk.events()] == [("pi5-error", "timeout" if how == "bound" else "signal-9")]
        assert _running(str(bk.bin / "orin-adb")) == [] == _running(str(bk.push))
        os.close(p5._hold(rh.h.state / "ota-pi5.lock"))
    finally:
        gate.set()


def test_cppc_f1_what_the_binary_says_at_an_exit_2_or_with_no_status_is_in_ota_lites_log(rh, bk, ota, monkeypatch):
    """Over the binary: its own text of a command line refused, a hand-over refused, a status not written."""
    def reason(img: Any, seq: int) -> Any:
        rh.put(img, seq=seq, companions=[bk.digest])
        bk.write()
        assert bk.apply(img) == "applied"
        return bk.events()[-1]["reason"]
    kuksa = bk.kuksa
    bk.behave(exit=2)
    assert reason(rh.v4, 1) == "usage: --kuksa is not HOST:PORT"
    bk.kuksa = kuksa
    real = ota.lite.pi5_frame
    monkeypatch.setattr(ota.lite, "pi5_frame", lambda s, g: real(s, g) + b"x")
    assert reason(rh.v5, 2) == "handover: the hand-over holds bytes after the ones its header names"
    monkeypatch.setattr(ota.lite, "pi5_frame", real)
    bk.behave(exit=1)
    assert bk.apply(rh.h.v1) == "applied"
    assert reason(rh.v4, 3) == "the status could not be written (IsADirectoryError): no result is recorded"


# --- the hand-over's end, written beside the status record for the connector ------------------------------------------

def _seen(rh: Rel) -> Any:
    p = rh.h.status_dir / "pi5-status.json"
    return json.loads(p.read_bytes()) if p.exists() else None


@pytest.mark.parametrize("result", ["applied", "rolled-back", "refused", "unreachable"])
def test_seen_the_hand_overs_result_is_written_beside_the_status_record_in_two_keys(rh, hk, ota, result):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    if result != "applied":
        hk.behave(result=result)
    assert hk.apply(rh.v4) == "applied"
    data = (rh.h.status_dir / "pi5-status.json").read_bytes()
    assert data == ('{"image_id":"%s","result":"%s"}' % (rh.v4.image_id, result)).encode("ascii")
    assert [e.get("result") for e in hk.events()] == [result]
    _three_keys(rh, "applied")                                   # status.json as it was
    assert sorted(p.name for p in rh.h.status_dir.iterdir()) == ["pi5-status.json", "status.json"]
    assert hk.apply(rh.h.v2) == "applied"                        # a record with no hand-over leaves it, naming its own image
    assert _seen(rh) == {"image_id": rh.v4.image_id, "result": result}


def test_seen_two_companions_and_a_refused_binary_are_written_as_refused(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest, "sha256:" + "7" * 64])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    assert _seen(rh) == {"image_id": rh.v4.image_id, "result": "refused"}
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    hk.write(dict(hk.section(), push_sha256="0" * 64))           # the binary fails its pin: refused with no spawn
    assert hk.apply(rh.v5) == "applied"
    assert hk.spawns() == [] and _seen(rh) == {"image_id": rh.v5.image_id, "result": "refused"}


@pytest.mark.parametrize("behave", [{"exit": 7, "status": False}, {"kill": 9, "status": False}, {"exit": 1, "status": False}],
                         ids=["exit-7", "signal-9", "no-status"])
def test_seen_a_hand_over_that_ended_as_an_error_removes_the_earlier_file(rh, hk, behave):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied" and _seen(rh) == {"image_id": rh.v4.image_id, "result": "applied"}
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    hk.behave(**behave)
    assert hk.apply(rh.v5) == "applied"
    assert [e["event"] for e in hk.events()][-1] == "pi5-error" and _seen(rh) is None
    _three_keys(rh, "applied")


def test_seen_an_exception_in_the_hand_over_removes_the_file_and_polling_goes_on(rh, hk, ota, monkeypatch):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied" and _seen(rh) is not None

    def boom(*a: Any, **kw: Any) -> Any:
        raise RuntimeError("x")
    monkeypatch.setattr(ota.lite, "pi5_spawn", boom)
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    assert hk.apply(rh.v5) == "applied"
    assert _seen(rh) is None and [e.get("error") for e in hk.events()][-1] == "RuntimeError"
    assert hk.apply(rh.h.v2) == "applied"


def test_seen_no_hand_over_writes_no_file_and_a_write_that_fails_is_logged_by_its_kind(rh, hk, ota, monkeypatch):
    rh.put(rh.v4, seq=1)                                         # no companion: no hand-over
    hk.write()
    assert hk.apply(rh.v4) == "applied" and _seen(rh) is None

    def full(*a: Any, **kw: Any) -> Any:
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(ota.lite, "write_pi5_seen", full)
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    assert hk.apply(rh.v5) == "applied"
    assert [(e["event"], e["result"]) for e in hk.events()] == [("pi5", "applied")]
    assert [e["error"] for e in rh.h.log() if e["event"] == "pi5-status-error"] == ["No space left on device"]
    assert hk.apply(rh.h.v2) == "applied"


def test_seen_the_writer_holds_the_file_the_two_keys_and_the_results_the_connector_reads(tmp_path, ota):
    """The connector's side holds the same literals (tests/test_sdv_connector_pi5.py) and reads these bytes."""
    L = ota.lite
    assert L.PI5_SEEN == "pi5-status.json" and L.PI5_SEEN_RESULTS == ("applied", "rolled-back", "refused", "unreachable")
    image = "sha256:" + "4" * 64
    for result in L.PI5_SEEN_RESULTS:
        L.write_pi5_seen(tmp_path, image, result)
        assert (tmp_path / "pi5-status.json").read_bytes() == ('{"image_id":"%s","result":"%s"}' % (image, result)).encode("ascii")
        assert os.name != "posix" or (os.stat(str(tmp_path / "pi5-status.json")).st_mode & 0o777) == 0o644
    with pytest.raises(ValueError):
        L.write_pi5_seen(tmp_path, image, "done")
    assert b"unreachable" in (tmp_path / "pi5-status.json").read_bytes(), "a refused value touched no file"
    L.write_pi5_seen(tmp_path, image, None)
    L.write_pi5_seen(tmp_path, image, None)                      # removing what is not there is no error
    assert sorted(p.name for p in tmp_path.iterdir()) == []


# --- the two records after a write that failed, after a reboot, and the two directories kept apart --------------------

def test_seen_a_write_that_fails_removes_the_earlier_file_so_it_never_names_another_hand_overs_end(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(result="unreachable")
    assert hk.apply(rh.v4) == "applied" and _seen(rh) == {"image_id": rh.v4.image_id, "result": "unreachable"}
    (rh.h.status_dir / ".pi5-status.json.tmp").mkdir()           # the next write fails at its temporary file
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    hk.behave(result="applied")
    assert hk.apply(rh.v5) == "applied"
    assert [e["event"] for e in rh.h.log() if e["event"] == "pi5-status-error"] == ["pi5-status-error"]
    assert _seen(rh) is None, "the earlier hand-over's end stood after a write that failed"
    kept = json.loads((rh.h.state / "status-kept.json").read_bytes())
    assert kept == {"pi5": {"image_id": rh.v5.image_id, "result": "applied"},
                    "status": {"image_id": rh.v5.image_id, "result": "applied"}}


def _reboot(rh: Rel) -> None:
    for p in list(rh.h.status_dir.iterdir()):
        p.unlink()


def test_seen_after_a_reboot_the_start_writes_both_records_again_from_the_state_directory(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    hk.behave(result="rolled-back")
    assert hk.apply(rh.v4) == "applied"
    status, seen = rh.h.status_bytes(), (rh.h.status_dir / "pi5-status.json").read_bytes()
    assert status is not None and b'"result":"applied"' in status and rh.v4.image_id.encode() in status
    _reboot(rh)                                                  # /run is empty; the container still runs
    u = rh.updater(**hk.kw())
    u.run_start()
    assert rh.h.status_bytes() == status, "the Orin's own image and result were not reported again after a reboot"
    assert (rh.h.status_dir / "pi5-status.json").read_bytes() == seen, "the Pi 5's result was gone after a reboot"
    assert sorted(e["record"] for e in rh.h.log() if e["event"] == "status-restored") == ["pi5", "status"]


def test_seen_a_start_without_a_reboot_leaves_both_records_and_one_with_nothing_kept_writes_none(rh, hk):
    u = rh.updater(**hk.kw())
    u.run_start()
    assert rh.h.status_bytes() is None and _seen(rh) is None     # nothing was ever processed: nothing is made up
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied"
    (rh.h.status_dir / "pi5-status.json").write_bytes(b"left-alone")
    before = rh.h.status_bytes()
    rh.updater(**hk.kw()).run_start()
    assert (rh.h.status_dir / "pi5-status.json").read_bytes() == b"left-alone" and rh.h.status_bytes() == before
    assert [e for e in rh.h.log() if e["event"] == "status-restored"] == []


def test_seen_a_hand_over_that_ended_as_an_error_is_not_written_again_after_a_reboot(rh, hk):
    rh.put(rh.v4, seq=1, companions=[hk.digest])
    hk.write()
    assert hk.apply(rh.v4) == "applied" and _seen(rh) is not None
    rh.put(rh.v5, seq=2, companions=[hk.digest])
    hk.behave(exit=7, status=False)
    assert hk.apply(rh.v5) == "applied" and _seen(rh) is None
    _reboot(rh)
    rh.updater(**hk.kw()).run_start()
    assert _seen(rh) is None and rh.h.status_bytes() is not None


def test_seen_what_is_kept_is_read_by_its_form_and_a_damaged_file_reads_as_nothing_kept(ota):
    L = ota.lite
    image = "sha256:" + "4" * 64
    assert L.parse_kept(None) == {"status": None, "pi5": None}
    both = {"status": {"image_id": None, "result": "rolled-back"}, "pi5": {"image_id": image, "result": "unreachable"}}
    assert L.parse_kept(json.dumps(both).encode()) == both
    assert L.parse_kept(json.dumps(dict(both, pi5=None)).encode()) == dict(both, pi5=None)
    for bad in (b"{", b"[]", b'{"status":{"image_id":null,"result":"done"},"pi5":{"image_id":"x","result":"applied"}}',
                b'{"result":"applied","status":{"result":"applied"},"pi5":{"image_id":"%s","result":"applied","more":1}}' % image.encode(),
                b'{"status":{"image_id":"x","result":"applied"},"pi5":null}', b'{"status":"applied","pi5":[]}'):
        assert L.parse_kept(bad) == {"status": None, "pi5": None}, bad


def _empty_run(host: Any) -> None:
    """A reboot: no container is left (_cut) and /run is empty."""
    _cut(host)
    for p in list(host.status_dir.iterdir()):
        p.unlink()


def test_seen_a_result_written_with_no_image_is_not_put_beside_the_image_that_starts_after_a_reboot(host):
    host.spool(host.v1.image_id)
    u = host.updater()
    assert u.poll_once() == "applied"
    was = dict(host.docker.containers)
    host.docker.containers.clear()                               # the app is left down: the status says so
    assert u._write_cut_status("rolled-back") and (host.status()["image_id"], host.status()["result"]) == (None, "rolled-back")
    for f in list(host.status_dir.iterdir()):                    # the reboot empties /run ...
        f.unlink()
    host.docker.containers.update(was)                           # ... and v1 is running again when run starts
    host.updater().run_start()
    assert host.docker.containers["sdv-ota-app"].image_id == host.v1.image_id
    got = host.status() if host.status_bytes() is not None else None
    assert got is None or (got["image_id"], got["result"]) != (host.v1.image_id, "rolled-back"), \
        "v1 runs and the status calls it rolled-back: the result was another image's"
    assert [e for e in host.log() if e["event"] == "status-restored"] == []


def test_seen_a_result_written_for_an_image_is_not_put_beside_no_image_when_it_fails_after_a_reboot(host):
    host.spool(host.v1.image_id)
    assert host.updater().poll_once() == "applied"
    _empty_run(host)
    host.behaviour[host.v1.image_id] = "silent"                  # the only image fails its check at the start
    host.updater().run_start()
    got = host.status() if host.status_bytes() is not None else None
    assert got is None or (got["image_id"], got["result"]) != (None, "applied"), "no image runs and the status says applied"
    assert [e for e in host.log() if e["event"] == "status-restored"] == []


@pytest.mark.parametrize("where", ["same", "inside", "around"])
def test_seen_run_and_reconcile_refuse_a_status_directory_that_is_the_state_directory_or_shares_its_path(rh, ota, where, capsys):
    h = rh.h
    (h.state / "sub").mkdir()
    status = {"same": h.state, "inside": h.state / "sub", "around": h.state.parent}[where]
    for cmd in (["run", "--once"], ["reconcile"]):
        args = cmd + ["--manifest", str(h.manifest_path), "--host-role", "pc", "--arch", "amd64", "--state", str(h.state),
                      "--status-dir", str(status), "--registry-file", str(h.registry_file)]
        assert ota.lite.main(args, docker=h.docker, source_factory=lambda: h.source) == 2
        assert "pi5-status.json of its own" in capsys.readouterr().err
    assert h.docker.calls == [] and ota.lite.status_dir_problems(h.status_dir, h.state) == []
