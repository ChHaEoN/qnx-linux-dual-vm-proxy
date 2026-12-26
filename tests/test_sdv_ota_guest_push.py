"""test_sdv_ota_guest_push.py -- guest_push.py and the guest's two scripts (sdv/ota/guest).

Every test runs on a stand-in for ssh and scp: a runner that records each argument vector and answers from a dictionary of the
guest's files. Nothing connects anywhere. The shell text the tool sends is also run once, by `sh`, against stand-in files
(where `sh` exists), so its waiting loop and its exit codes are exercised and not only read.

What it holds: the order of a push (manifest read, copies verified, clock, restart, request, status); the manifest it makes
passes ota-lite's own loader for host role pi4-linux; nothing is changed on the guest when the manifest would be refused or a
copy does not read back; the exit codes; the install archive holds every file the updater imports, and the two files the
root image's units name (ota/run, databroker/run) are in it, executable; the scripts name the paths, role and arch the tool uses
and the updater's own parser takes the start line.

The shell tests run the tool's own text, by `sh`, in a guest modelled in a temporary directory: the install archive unpacked,
only the directories tmpfiles.conf makes (so a directory the updater needs and the file does not list is missing, as on the
guest's /run at boot), a root that is not writable where it is read-only, the unit's start condition (the file must exist and be
executable), an updater that rewrites the status as the real one does (and answers a record it has seen already with nothing),
and a fake-hwclock that fails unless it is told its file. `SDV_G2_GUEST` names another copy of sdv/ota/guest
to run these tests against.

Does not demonstrate: a real ssh or scp, a guest, Docker, or any timing. Addresses are RFC 5737 documentation values.
"""
from __future__ import annotations

import ast
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_sdv_ota_release as signing  # its openssl helper: keys are made in pytest's directory only

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
GUEST = Path(os.environ.get("SDV_G2_GUEST", str(REPO / "sdv" / "ota" / "guest")))
OTA_DIR = REPO / "sdv" / "ota"
ADDR = "192.0.2.20"
STATE = "/data/sdv/state"


def _load(name: str, path: Path, extra: Optional[Path] = None) -> Any:
    if extra is not None and str(extra) not in sys.path:
        sys.path.insert(0, str(extra))
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec = importlib.util.spec_from_file_location(name, str(path))
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


gp = _load("guest_push_under_test", GUEST / "guest_push.py")
ota_manifest = gp.ota_manifest
lite = _load("ota_lite_for_guest_push", OTA_DIR / "ota_lite.py", OTA_DIR)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def make_tar(path: Path, tag: str = "a") -> str:
    """A docker-save-shaped tar of one image (an OCI layout): returns its config digest."""
    layer = ("layer " + tag).encode()
    config = json.dumps({"architecture": "arm64", "os": "linux", "tag": tag}).encode()
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                      "digest": "sha256:" + sha(config), "size": len(config)},
                           "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar",
                                       "digest": "sha256:" + sha(layer), "size": len(layer)}]}).encode()
    index = json.dumps({"schemaVersion": 2, "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json",
                                                          "digest": "sha256:" + sha(manifest), "size": len(manifest)}]}).encode()
    with tarfile.open(str(path), "w") as tf:
        for name, data in (("index.json", index), ("blobs/sha256/" + sha(manifest), manifest), ("blobs/sha256/" + sha(config), config),
                           ("blobs/sha256/" + sha(layer), layer)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return "sha256:" + sha(config)


KEY_FILE = "/data/sdv/keys/word"


class FakeGuest:
    """ssh and scp answered from a dictionary of files; every call is recorded as (kind, detail)."""

    def __init__(self, status: Optional[bytes] = b'{"image_id":null,"scenario":null,"result":"applied"}', request_rc: int = 0) -> None:
        self.files: Dict[str, bytes] = {KEY_FILE: b"bench\n"}          # what the install said; a signed push's test says its key
        self.calls: List[Tuple[str, str]] = []
        self.argvs: List[List[str]] = []
        self.status, self.request_rc = status, request_rc
        self.corrupt_tar = False
        self.corrupt_manifest = False
        self.broker_active = True
        self.exact_status = False                      # False: an applied status names the image requested, as the updater's does
        self.answered = b""
        self.before_move: Optional[Any] = None         # called just before the manifest is moved: the guest's manifest changes under the push

    def __call__(self, argv: List[str], data: Optional[bytes], timeout: float) -> Any:
        self.argvs.append(argv)
        R = gp.Result
        if argv[0] == "scp":
            local, remote = argv[-2], argv[-1].split(":", 1)[1]
            body = Path(local).read_bytes()
            if self.corrupt_tar and remote.endswith(".tar"):
                body += b"x"
            if self.corrupt_manifest and remote.endswith(".new"):
                body += b"x"
            self.files[remote] = body
            self.calls.append(("scp", remote))
            return R(0, b"", b"")
        cmd = argv[-1]
        if cmd.startswith("if [ -f") and "exit 6" in cmd:
            if self.before_move is not None:
                self.before_move(self)
            found = re.search(r'"\$h" = (\S+) \]', cmd)
            assert found is not None
            want = found.group(1)
            have = sha(self.files[gp.MANIFEST]) if gp.MANIFEST in self.files else "none"
            if want != have:
                return R(6, b"", b"")
            self.files[gp.MANIFEST] = self.files.pop(gp.MANIFEST + ".new")
            self.calls.append(("mv", gp.MANIFEST))
            return R(0, b"", b"")
        if cmd.startswith("if [ -f %s ]" % KEY_FILE):
            self.calls.append(("read-key", ""))
            return R(0, self.files.get(KEY_FILE, b""), b"")
        if cmd.startswith("if [ -e"):
            return R(0, b"hold\n" if shlex.split(cmd)[3] in self.files else b"", b"")
        if cmd.startswith("if [ -f"):
            self.calls.append(("read-manifest", ""))
            return R(0, self.files.get(gp.MANIFEST, b""), b"")
        if cmd.startswith("mkdir -p") and "tar -x" in cmd:
            self.calls.append(("unpack", str(len(data or b""))))
            self.files["__install__"] = data or b""
            return R(0, b"", b"")
        if cmd.startswith("mkdir -p"):
            self.calls.append(("mkdir", cmd))
            return R(0, b"", b"")
        if cmd.startswith("sha256sum"):
            path = shlex.split(cmd)[1]
            self.calls.append(("sha256sum", path))
            return R(0, ("%s  %s\n" % (sha(self.files[path]), path)).encode(), b"")
        if "fake-hwclock save" in cmd:
            self.calls.append(("clock", cmd))
            return R(0, b"guest clock was 1, now 2\n", b"")
        if cmd.startswith("systemctl restart sdv-ota"):
            self.calls.append(("restart-updater", ""))
            return R(0, b"", b"")
        if cmd.startswith("systemctl is-active"):
            self.calls.append(("is-active", cmd))
            return R(0 if self.broker_active else 3, b"", b"")
        if cmd.startswith("systemctl restart sdv-databroker"):
            self.calls.append(("restart-databroker", ""))
            return R(0, b"", b"")
        if cmd.startswith("docker load"):
            self.calls.append(("docker-load", cmd))
            return R(0, b"", b"")
        if cmd.startswith("rm -f"):
            self.calls.append(("request", cmd))
            body = self.status or b""
            if body and not self.exact_status:
                asked = re.search(r'"image_id":"(sha256:[0-9a-f]{64})"', cmd)
                try:
                    doc = json.loads(body)
                except ValueError:
                    doc = {}
                if asked and "image_id" in doc:
                    doc["image_id"] = asked.group(1)
                    body = json.dumps(doc, separators=(",", ":")).encode()
            self.answered = body
            return R(self.request_rc, body, b"")
        if cmd.startswith("cat " + gp.STATUS):
            self.calls.append(("status", ""))
            return R(0, self.status or b"", b"")
        raise AssertionError("unexpected remote command: %s" % cmd)

    def kinds(self) -> List[str]:
        return [k for k, _d in self.calls]


def remote(guest: FakeGuest, **kw: Any) -> Any:
    return gp.Remote(ADDR, runner=guest, **kw)


APPLIED = b'{"image_id":"sha256:' + b"11" * 32 + b'","scenario":null,"result":"applied"}'


def push(guest: FakeGuest, tmp_path: Path, tar: Path, version: str, request: bool = True, now: float = 1_797_292_800.0) -> Tuple[int, List[str]]:
    out: List[str] = []
    work = tmp_path / ("work-" + version)
    work.mkdir(exist_ok=True)
    rc = gp.do_push(remote(guest), tar, version, request, out.append, work, lambda: now, bench=True)
    return rc, out


# --- the manifest -------------------------------------------------------------------------------------------------------------

def test_the_manifest_of_a_first_install_passes_the_updaters_loader_for_the_new_role(tmp_path):
    tar = tmp_path / "v.tar"
    image = make_tar(tar)
    m = gp.build_manifest(None, "1.0.0", image, "sha256:" + sha(tar.read_bytes()), "2026-12-19", bench=True)
    p = tmp_path / "outside" / "manifest.json"
    p.parent.mkdir()
    p.write_bytes(gp.manifest_bytes(m))
    loaded = ota_manifest.load(p, "pi4-linux", "arm64")
    assert loaded["host_role"] == "pi4-linux" and loaded["arch"] == "arm64"
    [c] = loaded["components"]
    assert c["name"] == "vehicle-view" and c["class"] == "app" and c["image_id"] == image and c["app_version"] == "1.0.0"
    assert c["pull"]["via"] == "tar" and c["pull"]["tar_path"].startswith("/data/sdv/images/vehicle-view-1.0.0-")
    assert c["allowed_scenarios"] == ["none"] and [s["name"] for s in loaded["scenarios"]] == ["none"]
    with pytest.raises(ota_manifest.ManifestRefused):
        ota_manifest.load(p, "orin", "arm64")


def test_the_manifest_keeps_earlier_entries_replaces_the_same_image_and_refuses_too_many(tmp_path):
    a, b = tmp_path / "a.tar", tmp_path / "b.tar"
    ia, ib = make_tar(a, "a"), make_tar(b, "b")
    m1 = gp.build_manifest(None, "1.0.0", ia, "sha256:" + "01" * 32, "2026-12-19", bench=True)
    m2 = gp.build_manifest(m1, "1.0.1", ib, "sha256:" + "02" * 32, "2026-12-20", bench=True)
    assert [c["app_version"] for c in m2["components"]] == ["1.0.0", "1.0.1"] and m2["written"] == "2026-12-20"
    assert len(m2["scenarios"]) == 1
    m3 = gp.build_manifest(m2, "1.0.5", ia, "sha256:" + "03" * 32, "2026-12-21", bench=True)           # the same image again: replaced
    assert [c["app_version"] for c in m3["components"]] == ["1.0.1", "1.0.5"]
    assert json.loads(json.dumps(m1))["components"][0]["app_version"] == "1.0.0"          # the input is not changed
    full = json.loads(json.dumps(m3))
    full["components"] = [dict(full["components"][0], image_id="sha256:%064x" % i) for i in range(gp.MAX_COMPONENTS)]
    with pytest.raises(gp.PushError, match="more than"):
        gp.build_manifest(full, "1.0.9", ia, "sha256:" + "04" * 32, "2026-12-22", bench=True)


def test_a_manifest_the_updater_would_refuse_is_refused_here_first(tmp_path):
    a = tmp_path / "a.tar"
    ia = make_tar(a)
    other_role = gp.build_manifest(None, "1.0.0", ia, "sha256:" + "01" * 32, "2026-12-19", bench=True)
    other_role["host_role"] = "orin"
    with pytest.raises(gp.PushError, match="refused"):
        gp.build_manifest(other_role, "1.0.1", "sha256:" + "22" * 32, "sha256:" + "02" * 32, "2026-12-19", bench=True)


def test_the_image_id_is_the_config_digest_and_a_broken_tar_is_refused(tmp_path):
    t = tmp_path / "a.tar"
    image = make_tar(t)
    assert gp.image_id_of(t) == image
    t2 = tmp_path / "no-index.tar"
    with tarfile.open(str(t2), "w") as tf:
        info = tarfile.TarInfo("x")
        tf.addfile(info, io.BytesIO(b""))
    with pytest.raises((gp.PushError, gp.ota_docker.ProofError)):
        gp.image_id_of(t2)


def _save_tar(path: Path, config: bytes, named: Any = None, stored: Optional[bytes] = None) -> Path:
    """make_tar's shape with the parts given: `named` is the config digest the manifest gives (the config's own when
    None), `stored` the bytes kept under the config's name (the config when None)."""
    digest = "sha256:" + sha(config)
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                                      "digest": digest if named is None else named, "size": len(config)}, "layers": []}).encode()
    index = json.dumps({"schemaVersion": 2, "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json",
                                                          "digest": "sha256:" + sha(manifest), "size": len(manifest)}]}).encode()
    with tarfile.open(str(path), "w") as tf:
        for name, data in (("index.json", index), ("blobs/sha256/" + sha(manifest), manifest),
                           ("blobs/sha256/" + sha(config), config if stored is None else stored)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return path


def test_a_config_changed_under_its_name_is_refused_though_it_still_reads_as_arm64(tmp_path):
    config = json.dumps({"architecture": "arm64", "os": "linux", "tag": "a"}).encode()
    assert gp.image_id_of(_save_tar(tmp_path / "good.tar", config)) == "sha256:" + sha(config)
    other = config.replace(b'"tag": "a"', b'"tag": "b"')
    assert json.loads(other)["architecture"] == "arm64" and len(other) == len(config)
    with pytest.raises(gp.PushError, match="^a blob of the tar does not hash to its name$"):
        gp.image_id_of(_save_tar(tmp_path / "changed.tar", config, stored=other))


@pytest.mark.parametrize("named", ["sha256:abc", "md5:" + "a" * 32, "sha256:" + "A" * 64, 5, None, ["sha256:" + "a" * 64]])
def test_a_manifest_whose_config_digest_is_no_sha256_is_refused_as_that(tmp_path, named):
    config = json.dumps({"architecture": "arm64", "os": "linux"}).encode()
    manifest_named = named if named is not None else {"no": "digest"}
    with pytest.raises(gp.PushError, match="^the tar's config digest is not a sha256$"):
        gp.image_id_of(_save_tar(tmp_path / "t.tar", config, named=manifest_named))


def test_an_image_that_is_not_arm64_is_refused_when_its_tar_is_read(tmp_path):
    t = tmp_path / "amd.tar"
    make_tar(t, "x")
    cfg = json.dumps({"architecture": "amd64", "os": "linux", "tag": "x"}).encode()
    assert "amd64" in cfg.decode()
    t2 = tmp_path / "amd64.tar"
    layer = b"l"
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": "sha256:" + sha(cfg), "size": len(cfg)},
                           "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": "sha256:" + sha(layer), "size": 1}]}).encode()
    index = json.dumps({"schemaVersion": 2, "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json",
                                                          "digest": "sha256:" + sha(manifest), "size": len(manifest)}]}).encode()
    with tarfile.open(str(t2), "w") as tf:
        for name, data in (("index.json", index), ("blobs/sha256/" + sha(manifest), manifest), ("blobs/sha256/" + sha(cfg), cfg),
                           ("blobs/sha256/" + sha(layer), layer)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    with pytest.raises(gp.PushError, match="not for arm64"):
        gp.image_id_of(t2)


def test_the_request_record_is_the_spools_form_and_nothing_else_is_taken():
    assert gp.request_bytes("sha256:" + "ab" * 32) == b'{"image_id":"sha256:' + b"ab" * 32 + b'","scenario":null}'
    for bad in ("", "sha256:abc", "sha256:" + "AB" * 32, "latest", "sha256:" + "ab" * 32 + "\n"):
        with pytest.raises(gp.PushError):
            gp.request_bytes(bad)


# --- a push --------------------------------------------------------------------------------------------------------------------

def test_a_push_goes_in_the_specs_order_and_prints_the_status(tmp_path):
    tar = tmp_path / "v1.tar"
    image = make_tar(tar)
    guest = FakeGuest(status=APPLIED)
    rc, out = push(guest, tmp_path, tar, "1.0.0")
    assert rc == 0 and out == ["guest clock was 1, now 2", guest.answered.decode()] and json.loads(guest.answered)["image_id"] == image
    assert guest.kinds() == ["read-key", "read-manifest", "mkdir", "scp", "sha256sum", "scp", "sha256sum", "mv", "clock", "restart-updater",
                             "request"]
    tar_remote = [d for k, d in guest.calls if k == "scp"][0]
    assert tar_remote == "/data/sdv/images/vehicle-view-1.0.0-%s.tar" % image.split(":")[1][:12]
    m = json.loads(guest.files[gp.MANIFEST])
    assert m["components"][0]["pull"]["tar_sha256"] == "sha256:" + sha(tar.read_bytes())
    assert gp.MANIFEST + ".new" not in guest.files                                  # moved into place, no leftover
    clock = [d for k, d in guest.calls if k == "clock"][0]
    assert "-lt 1797292800" in clock and "date -u -s @1797292800 >/dev/null || exit 1" in clock and clock.endswith("fake-hwclock save")
    assert "set -a; . /etc/default/fake-hwclock; set +a;" in clock
    request = [d for k, d in guest.calls if k == "request"][0]
    assert json.dumps({"image_id": image, "scenario": None}, separators=(",", ":")) in request


def test_a_second_push_reads_the_first_ones_manifest_and_keeps_its_entry(tmp_path):
    t1, t2 = tmp_path / "v1.tar", tmp_path / "v2.tar"
    make_tar(t1, "a")
    make_tar(t2, "b")
    guest = FakeGuest(status=APPLIED)
    push(guest, tmp_path, t1, "1.0.0")
    push(guest, tmp_path, t2, "1.0.1")
    assert [c["app_version"] for c in json.loads(guest.files[gp.MANIFEST])["components"]] == ["1.0.0", "1.0.1"]


@pytest.mark.parametrize("body,rc", [
    (b'{"image_id":null,"scenario":null,"result":"applied"}', 0),
    (b'{"image_id":null,"scenario":null,"result":"rolled-back"}', 1),
    (b'{"image_id":null,"scenario":null,"result":"refused"}', 1)])
def test_the_exit_code_follows_the_result(body, rc, tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    assert push(FakeGuest(status=body), tmp_path, tar, "1.0.2")[0] == rc


def test_no_request_stops_after_the_restart(tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest()
    rc, out = push(guest, tmp_path, tar, "1.0.0", request=False)
    assert rc == 0 and guest.kinds()[-1] == "restart-updater" and "request" not in guest.kinds() and "no request" in out[-1]


def test_a_status_that_never_changes_exits_three_and_an_unwritable_spool_is_refused(tmp_path):
    out: List[str] = []
    guest = FakeGuest(request_rc=3)
    assert gp.do_request(remote(guest), "sha256:" + "ab" * 32, out.append) == 3 and "no answer" in out[0]
    with pytest.raises(gp.PushError, match="spool"):
        gp.do_request(remote(FakeGuest(request_rc=4)), "sha256:" + "ab" * 32, out.append)
    with pytest.raises(gp.PushError, match="could not write its status"):
        gp.do_request(remote(FakeGuest(request_rc=5)), "sha256:" + "ab" * 32, out.append)
    with pytest.raises(gp.PushError):
        gp.do_request(remote(FakeGuest(request_rc=255)), "sha256:" + "ab" * 32, out.append)
    with pytest.raises(gp.PushError, match="status record"):
        gp.do_request(remote(FakeGuest(status=b'{"result":"applied"}')), "sha256:" + "ab" * 32, out.append)
    with pytest.raises(gp.PushError, match="status record"):
        gp.do_request(remote(FakeGuest(status=b"not json")), "sha256:" + "ab" * 32, out.append)


def test_an_applied_status_naming_another_image_is_refused(tmp_path):
    """The status is the answer to this request: a result for another image (an earlier request's) is not taken for it."""
    guest = FakeGuest(status=b'{"image_id":"sha256:' + b"11" * 32 + b'","scenario":null,"result":"applied"}')
    guest.exact_status = True
    out: List[str] = []
    with pytest.raises(gp.PushError, match="another image"):
        gp.do_request(remote(guest), "sha256:" + "ab" * 32, out.append)
    assert out == []
    guest = FakeGuest(status=b'{"image_id":"sha256:' + b"ab" * 32 + b'","scenario":null,"result":"applied"}')
    guest.exact_status = True
    assert gp.do_request(remote(guest), "sha256:" + "ab" * 32, out.append) == 0


def test_a_manifest_that_changed_on_the_guest_since_it_was_read_is_not_replaced(tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest(status=APPLIED)
    guest.before_move = lambda g: g.files.__setitem__(gp.MANIFEST, b"{}")
    with pytest.raises(gp.PushError, match="changed since it was read: run the push again"):
        push(guest, tmp_path, tar, "1.0.0")
    assert guest.files[gp.MANIFEST] == b"{}" and "restart-updater" not in guest.kinds()


def test_a_request_for_any_image_id_is_sent_whether_or_not_the_manifest_lists_it():
    guest = FakeGuest(status=b'{"image_id":null,"scenario":null,"result":"refused"}')
    out: List[str] = []
    assert gp.do_request(remote(guest), "sha256:" + "cd" * 32, out.append) == 1 and guest.kinds() == ["request"]


def test_a_copy_that_does_not_read_back_stops_the_push_before_the_manifest_or_the_updater(tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest()
    guest.corrupt_tar = True
    with pytest.raises(gp.PushError, match="not the tar"):
        push(guest, tmp_path, tar, "1.0.0")
    assert gp.MANIFEST not in guest.files and not {"mv", "clock", "restart-updater", "request"} & set(guest.kinds())
    guest = FakeGuest()
    guest.corrupt_manifest = True
    with pytest.raises(gp.PushError, match="not the one sent"):
        push(guest, tmp_path, tar, "1.0.0")
    assert gp.MANIFEST not in guest.files and not {"mv", "clock", "restart-updater", "request"} & set(guest.kinds())


def test_nothing_is_changed_on_the_guest_when_the_manifest_would_be_refused(tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest()
    guest.files[gp.MANIFEST] = (b'{"manifest_version": 1, "components": [], "scenarios": [], "host_role": "orin", "arch": "arm64", '
                                b'"written": "2026-12-19"}')
    with pytest.raises(gp.PushError, match="refused"):
        push(guest, tmp_path, tar, "1.0.0")
    assert guest.kinds() == ["read-key", "read-manifest"]
    guest = FakeGuest()
    guest.files[gp.MANIFEST] = b"[]"
    with pytest.raises(gp.PushError, match="not a manifest"):
        push(guest, tmp_path, tar, "1.0.0")
    assert guest.kinds() == ["read-key", "read-manifest"]


@pytest.mark.parametrize("version", ["1.0", "01.0.0", "1.0.0-rc1", "1.0.1000", "", "v1.0.0"])
def test_a_version_that_is_not_the_manifests_form_is_refused_before_any_call(version, tmp_path):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest()
    with pytest.raises(gp.PushError, match="version"):
        push(guest, tmp_path, tar, version)
    assert guest.calls == []


def test_a_missing_tar_is_refused_before_any_call(tmp_path):
    guest = FakeGuest()
    with pytest.raises(gp.PushError, match="--tar"):
        push(guest, tmp_path, tmp_path / "none.tar", "1.0.0")
    assert guest.calls == []


# --- the connection -----------------------------------------------------------------------------------------------------------------

def test_the_ssh_and_scp_argument_vectors():
    r = gp.Remote(ADDR, user="root", identity="/keys/k", known_hosts="/keys/kh", port=2222)
    ssh = r.ssh_argv("true")
    assert ssh[0] == "ssh" and ssh[-2:] == ["root@%s" % ADDR, "true"] and "BatchMode=yes" in ssh and "PasswordAuthentication=no" in ssh
    assert ssh[ssh.index("-p") + 1] == "2222" and ssh[ssh.index("-i") + 1] == "/keys/k" and 'UserKnownHostsFile="/keys/kh"' in ssh
    scp = r.scp_argv("/tmp/x", "/data/sdv/y")
    assert scp[0] == "scp" and scp[-2:] == ["/tmp/x", "root@%s:/data/sdv/y" % ADDR] and scp[scp.index("-P") + 1] == "2222"


@pytest.mark.parametrize("kw", [{"addr": "guest.invalid"}, {"addr": "192.0.2.300"}, {"addr": "-oProxyCommand=x"}, {"addr": "::1"},
                                {"user": "-oProxyCommand=x"}, {"user": "Root"}, {"user": ""}, {"user": "a b"}, {"port": 0}, {"port": 70000}])
def test_a_wrong_address_user_or_port_is_refused(kw):
    args = dict(addr=ADDR)
    args.update(kw)
    with pytest.raises(gp.PushError):
        gp.Remote(**args)


def test_main_prints_a_refusal_without_the_value_and_exits_two(capsys, tmp_path):
    rc = gp.main(["status", "--guest", "guest.invalid"], FakeGuest())
    assert rc == 2 and "guest.invalid" not in capsys.readouterr().err
    assert gp.main(["push", "--guest", ADDR, "--tar", str(tmp_path / "x.tar"), "--version", "1.0.0"], FakeGuest()) == 2


def test_main_runs_each_command_through_the_runner(capsys, tmp_path):
    tar = tmp_path / "v.tar"
    image = make_tar(tar)
    guest = FakeGuest(status=APPLIED)
    out: List[str] = []
    assert gp.main(["push", "--guest", ADDR, "--tar", str(tar), "--version", "1.0.0", "--unsigned", "--bench"], guest, out.append) == 0
    assert gp.main(["request", "--guest", ADDR, "--image-id", image], guest, out.append) == 0
    assert gp.main(["status", "--guest", ADDR], guest, out.append) == 0
    assert out == ["guest clock was 1, now 2"] + [guest.answered.decode()] * 2 + [APPLIED.decode()] and guest.kinds()[-2:] == ["request", "status"]


# --- install ---------------------------------------------------------------------------------------------------------------------

def test_the_install_archive_holds_every_file_with_nothing_outside_data_sdv():
    data = gp.install_archive(REPO, {"databroker.env": b"DATABROKER_IMAGE=x\n"}, 1_797_292_800)
    with tarfile.open(fileobj=io.BytesIO(data)) as tf:
        names = tf.getnames()
        assert names[:-1] == [dst for _s, dst in gp.INSTALL_FILES] and names[-1] == "databroker.env"
        for m in tf:
            want = 0o755 if m.name in ("ota/run", "databroker/run") else 0o644
            assert not m.name.startswith(("/", "..")) and ".." not in m.name.split("/") and m.isreg() and m.mode == want and m.mtime == 1_797_292_800
            assert m.uname == m.gname == "root"
        assert tf.extractfile("repo/sdv/ota/ota_lite.py").read() == (REPO / "sdv/ota/ota_lite.py").read_bytes()


def _imports(path: Path) -> List[str]:
    out: List[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.append(node.module)
    return out


def test_the_install_holds_every_module_the_updater_imports_but_the_pi5_ones():
    installed = {Path(src).stem for src, _d in gp.INSTALL_FILES if src.endswith(".py")}
    for name in ("ota_lite", "ota_docker", "ota_health", "ota_manifest", "release", "ota_kuksa"):
        for mod in _imports(OTA_DIR / (name + ".py")):
            local = (OTA_DIR / (mod + ".py")).exists() or (REPO / "sdv" / "connector" / (mod + ".py")).exists()
            if local and mod not in installed:
                assert mod in ("adb_image", "ota_pi5", "pi5_payload"), "%s imports %s, which install does not carry" % (name, mod)
    assert {"ota_pi5", "pi5_payload"}.isdisjoint(installed)
    assert (REPO / "sdv" / "connector" / "appstate.py").is_file()
    # ota_health finds both of these by their place under its repo root
    health_src = (OTA_DIR / "ota_health.py").read_text(encoding="utf-8")
    assert 'REPO / "sdv" / "connector" / "appstate.py"' in health_src
    assert 'REPO / "sdv" / "apps" / "hard-brake-hazard" / "appstate.schema.json"' in health_src
    dsts = {dst for _s, dst in gp.INSTALL_FILES}
    assert {"repo/sdv/connector/appstate.py", "repo/sdv/apps/hard-brake-hazard/appstate.schema.json"} <= dsts


def test_install_unpacks_writes_the_broker_env_loads_the_image_and_restarts_the_broker(tmp_path):
    guest = FakeGuest()
    tar = tmp_path / "broker.tar"
    tar.write_bytes(b"x")
    out: List[str] = []
    ref = "ghcr.io/example/databroker@sha256:" + "ab" * 32
    assert gp.do_install(remote(guest), ref, tar, out.append, REPO, lambda: 1_797_292_800.0) == 0
    assert guest.kinds() == ["read-key", "unpack", "mkdir", "scp", "docker-load", "restart-databroker", "is-active"]
    cmds = [d for k, d in guest.calls if k in ("docker-load",)]
    assert all(c.endswith("&& sync") for c in cmds)
    assert [a[-1] for a in guest.argvs if "tar -x" in a[-1]][0].endswith("&& sync")
    with tarfile.open(fileobj=io.BytesIO(guest.files["__install__"])) as tf:
        assert tf.extractfile("databroker.env").read() == ("DATABROKER_IMAGE=%s\n" % ref).encode()
    guest = FakeGuest()
    gp.do_install(remote(guest), None, None, out.append, REPO)
    assert guest.kinds() == ["read-key", "unpack"]


def test_an_install_whose_broker_does_not_stay_active_fails(tmp_path):
    """A unit whose start condition is unmet restarts with status 0 and stays inactive: the install asks for the state."""
    guest = FakeGuest()
    guest.broker_active = False
    with pytest.raises(gp.PushError, match="active"):
        gp.do_install(remote(guest), "sha256:" + "ab" * 32, None, print, REPO, lambda: 1_797_292_800.0)


@pytest.mark.parametrize("ref", ["", "latest", "sha256:abc", "x y@sha256:" + "ab" * 32, "UPPER@sha256:" + "ab" * 32,
                                 "a@sha256:" + "ab" * 32 + "\nX=1"])
def test_a_databroker_reference_that_is_not_an_id_or_a_digest_reference_is_refused(ref):
    guest = FakeGuest()
    with pytest.raises(gp.PushError):
        gp.do_install(remote(guest), ref, None, print, REPO)
    assert guest.calls == []


def test_a_databroker_tar_that_is_no_file_is_refused_before_anything_is_copied(tmp_path):
    guest = FakeGuest()
    with pytest.raises(gp.PushError, match="^--databroker-tar is not a file$"):
        gp.do_install(remote(guest), "sha256:" + "ab" * 32, tmp_path / "absent.tar", print, REPO, lambda: 1_797_292_800.0)
    assert guest.kinds() == ["read-key", "unpack"]


def test_a_databroker_tar_needs_its_image_name():
    with pytest.raises(gp.PushError, match="needs"):
        gp.do_install(remote(FakeGuest()), None, Path("x.tar"), print, REPO)




# --- the two scripts the root image's units run ---------------------------------------------------------------------------------

def _script_lines(name: str) -> List[str]:
    return [ln for ln in (GUEST / name).read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]


def _install_name(src: str) -> str:
    return [d for s_, d in gp.INSTALL_FILES if s_ == "sdv/ota/guest/" + src][0]


def test_the_updaters_script_runs_run_with_the_role_the_manifest_and_the_state_the_tool_uses():
    lines = _script_lines("ota-run.sh")
    assert lines[0] == "systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1"
    assert lines[1] == "[ -s %s ] || exit 0" % gp.MANIFEST
    i, j = lines.index("unset SDV_VSS_AUTH"), lines.index("fi")         # sdv/vssauth's switch: tests/test_sdv_vssauth.py runs it
    assert (i, j) == (2, 6)
    del lines[i:j + 1]
    i, j = 2, lines.index("fi")                                          # the vehicle's word: only where install --hold brought it
    side = " ".join(lines[i:j + 1])
    assert all("/data/sdv/%s " % f in side for f in ("hold/sdv-hold", "hold/key", "hold/vehicle")) and "--file %s " % gp.VEHICLE_FILE in side
    assert side.index("rm -f %s" % gp.VEHICLE_FILE) < side.index("sdv-hold guest"), "a word of an earlier start goes first"
    del lines[i:j + 1]
    assert lines[2].startswith("peer=$(sed ") and lines[3].endswith(' ${peer:+--feed-peer "$peer"}')
    argv = shlex.split(lines[3].rpartition(" ${peer:+")[0])
    assert argv[:5] == ["PYTHONPATH=/opt/sdv/py", "exec", "/usr/bin/python3", "-B", "/data/sdv/repo/sdv/ota/ota_lite.py"] and argv[5] == "run"
    assert len(lines) == 4 and "repo/sdv/ota/ota_lite.py" in [d for _s, d in gp.INSTALL_FILES]
    args = lite.build_parser().parse_args(argv[5:])                      # the updater's own parser takes the line
    assert (args.host_role, args.arch, args.manifest, args.state) == (gp.HOST_ROLE, gp.ARCH, gp.MANIFEST, "/data/sdv/state")
    assert args.vss_gen == "/data/sdv/signals/appstate.vss.json"
    assert "--once" not in argv and _install_name("ota-run.sh") == "ota/run"


def test_the_databroker_script_serves_the_signal_file_on_loopback_as_a_locked_down_container():
    lines = _script_lines("databroker-run.sh")
    i, j = lines.index("set -- --insecure"), lines.index("fi")         # sdv/vssauth's switch: tests/test_sdv_vssauth.py runs it, off and on
    assert i == 3 and lines[i + 3] == "if [ -e /data/sdv/vss-auth.env ]; then"
    del lines[i:j + 1]
    assert lines[:5] == ["systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1", "[ -s /data/sdv/databroker.env ] || exit 0",
                         ". /data/sdv/databroker.env", "docker rm -f sdv-databroker >/dev/null 2>&1", lines[4]]
    start = lines[4]
    assert start.startswith("exec docker run --pull never --rm --name sdv-databroker ") and len(lines) == 5
    for word in ("--network host", "--read-only", "--cap-drop ALL", "--security-opt no-new-privileges", "--memory 256m", "--pids-limit 512",
                 "-v /data/sdv/signals:/signals:ro", '"$DATABROKER_IMAGE"', "--vss /signals/appstate.vss.json", "--address 127.0.0.1",
                 '--port 55555 "$@"'):
        assert word in start, word
    assert "-p " not in start and "--privileged" not in start and "docker.sock" not in start
    assert "signals/appstate.vss.json" in [d for _s, d in gp.INSTALL_FILES] and _install_name("databroker-run.sh") == "databroker/run"
    assert lite.KUKSA_ADDRESS == "127.0.0.1:55555"


def test_the_tmpfiles_make_the_directories_the_updater_reads_and_writes():
    made = _tmpfiles()
    # the lock is a file: ota-lite takes it for a signed switch and never makes it
    assert [p for p, r in made.items() if r[0] != "d"] == [lite.SCENARIO_LOCK] and made[lite.SCENARIO_LOCK][0] == "f"
    assert gp.STATEMENTS in made and gp.KEYS in made and gp.ARMED == lite.OTA_ARMED_MARKER
    assert {"/data/sdv/state", "/data/sdv/images", "/data/sdv/signals", "/run/sdv-local/spool/v1", "/run/sdv-local/ota",
            "/run/sdv-local/ota/docker"} <= set(made)
    assert made["/run/sdv-local/ota"][2] == "0700" and made["/data/sdv/state"][2] == "0700" and made["/run/sdv-local/spool/v1"][2] == "0755"
    assert str(Path(gp.SPOOL).parent).replace("\\", "/") in made and gp.IMAGES in made
    # the updater writes status.json into a directory only a reconcile repair ever makes: /run is empty at every boot
    assert str(Path(gp.STATUS).parent).replace("\\", "/") in made and str(Path(gp.STATUS).parent.parent).replace("\\", "/") in made
    for name in ("ota-run.sh", "databroker-run.sh"):
        assert _script_lines(name)[0] == "systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1"


def _tmpfiles() -> Dict[str, List[str]]:
    rows = [ln.split() for ln in (GUEST / "tmpfiles.conf").read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    return {r[1]: r for r in rows}


def test_the_archive_carries_the_two_scripts_executable_and_nothing_else_executable():
    with tarfile.open(fileobj=io.BytesIO(gp.install_archive(REPO, {}, 1))) as tf:
        modes = {m.name: m.mode for m in tf}
    assert modes["ota/run"] == 0o755 and modes["databroker/run"] == 0o755
    assert {n for n, m in modes.items() if m != 0o644} == {"ota/run", "databroker/run"}
    assert not any(n.endswith(".service") for n in modes)           # a unit under /data is never loaded: systemd reads units before the mount


def test_the_units_and_the_tool_hold_no_address_name_key_or_account():
    for p in list(GUEST.iterdir()) + [REPO / "sdv" / "apps" / "vehicle-view" / f for f in ("app.py", "Dockerfile", "appstate.vss.json")]:
        if p.is_dir() or p.suffix == ".pyc":
            continue
        text = p.read_text(encoding="utf-8")
        assert not re.search(r"\b(?:10|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d+\.\d+(?:\.\d+)?\b", text), p.name
        assert "BEGIN" not in text and "ssh-ed25519" not in text and "AKIA" not in text, p.name


# --- the shell text, run, in a modelled guest ------------------------------------------------------------------------------------

SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(SH is None or sys.platform == "win32", reason="needs a POSIX sh with stat -c")


class Guest:
    """The guest in a directory: the install archive unpacked under data/sdv, and only the directories tmpfiles.conf lists made
    (re-rooted under `fs`). `unit_runs` is the unit's start condition: the file exists and is executable."""

    def __init__(self, tmp_path: Path) -> None:
        self.fs = tmp_path / "fs"
        self.fs.mkdir()
        self.bin = tmp_path / "bin"
        self.bin.mkdir()
        self.modes: Dict[str, int] = {}                  # the archive's modes: a Windows checkout cannot keep an executable bit

    def at(self, path: str) -> Path:
        return self.fs / path.lstrip("/")

    def install(self) -> None:
        root = self.at(gp.ROOT)
        root.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(gp.install_archive(REPO, {}, 1_797_292_800))) as tf:
            for m in tf:
                dst = root / m.name
                dst.parent.mkdir(parents=True, exist_ok=True)
                f = tf.extractfile(m)
                assert f is not None
                dst.write_bytes(f.read())
                dst.chmod(m.mode)
                self.modes[str(dst.relative_to(root)).replace("\\", "/")] = m.mode

    def tmpfiles(self) -> None:
        """What `systemd-tmpfiles --create tmpfiles.conf` makes, and nothing else: the root is not writable and /run is empty."""
        text = self.at("/data/sdv/tmpfiles.conf").read_text(encoding="utf-8")
        for ln in text.splitlines():
            if ln.strip() and not ln.startswith("#"):
                kind, path = ln.split()[:2]
                self.at(path).parent.mkdir(parents=True, exist_ok=True)
                if kind == "d":
                    self.at(path).mkdir(exist_ok=True)
                else:
                    self.at(path).touch()

    def unit_runs(self, name: str) -> bool:
        f = self.at("/data/sdv/%s/run" % name)
        return f.is_file() and bool(self.modes.get("%s/run" % name, 0) & 0o111)

    def stub(self, name: str, body: str) -> Path:
        p = self.bin / name
        p.write_text("#!/bin/sh\n" + body, encoding="utf-8")
        p.chmod(0o755)
        return p


def test_the_install_makes_both_files_the_root_images_units_start_and_the_tmpfiles_make_the_status_directory(tmp_path):
    """The archive holds the two files the units' start condition names (ota/run and databroker/run), not `.service` files under
    /data, which are never loaded; and the status directory is in tmpfiles.conf."""
    g = Guest(tmp_path)
    g.install()
    assert g.unit_runs("ota") and g.unit_runs("databroker")
    g.tmpfiles()
    assert g.at(gp.STATUS).parent.is_dir()


@needs_sh
def test_the_unpacked_updater_answers_a_request_with_a_status_on_a_guest_with_only_the_tmpfiles_directories(tmp_path):
    """The installed layout run by the updater itself on a stand-in Docker: every directory it writes comes from tmpfiles.conf."""
    import test_sdv_ota as base
    ota = types_namespace(base)
    g = Guest(tmp_path)
    g.install()
    g.tmpfiles()
    (tmp_path / "h").mkdir()
    host = base.Host(ota, tmp_path / "h")
    img = base.make_image("g2", "arm64")
    tar = g.at(gp.IMAGES) / "vehicle-view-1.0.0.tar"
    tar_bytes = base.save_tar(tar, img)
    host.versions[img.image_id] = "1.0.0"
    host.fields = ota.health.leaf_fields(gp.APP)[1]
    m = gp.build_manifest(None, "1.0.0", img.image_id, "sha256:" + sha(tar_bytes), "2026-12-19", bench=True)
    m["components"][0]["pull"]["tar_path"] = str(tar)
    manifest = g.at(gp.MANIFEST)
    manifest.write_text(json.dumps(m), encoding="utf-8")
    spool_dir, status_dir, state = g.at(gp.SPOOL).parent, g.at(gp.STATUS).parent, g.at(STATE)
    assert not (status_dir / "status.json").exists()
    (spool_dir / "desired.json").write_bytes(gp.request_bytes(img.image_id))
    args = ["run", "--once", "--manifest", str(manifest), "--host-role", gp.HOST_ROLE, "--arch", gp.ARCH, "--state", str(state),
            "--spool-dir", str(spool_dir), "--status-dir", str(status_dir), "--runtime-dir", str(g.at("/run/sdv-local/ota")),
            "--docker-config", str(g.at("/run/sdv-local/ota/docker")), "--marker", str(tmp_path / "twin-control"),
            "--lock", str(host.lock), "--registry-file", str(host.registry_file), "--home", str(host.home)]
    assert lite.main(args, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono, wall=host.clock.time,
                     sleep=host.clock.sleep, hook=host.hook) == 0
    assert json.loads((status_dir / "status.json").read_text(encoding="utf-8")) == {"image_id": img.image_id, "scenario": None, "result": "applied"}
    assert "status-error" not in (state / "ota-lite.jsonl").read_text(encoding="utf-8")


def types_namespace(base: Any) -> Any:
    import types
    mods = {n: base._import(OTA_DIR, "ota_" + n) for n in ("lite", "manifest", "docker", "health")}
    return types.SimpleNamespace(**mods)


class Updater(threading.Thread):
    """The updater's side of the log and the status, as ota_lite.py does them: it reads the spool, skips a record whose sha256
    equals the mark in <state>/processed, otherwise writes the mark, appends `record` and `status` lines to the log, and
    rewrites status.json through a rename. `noise` makes a reconcile-style rewrite of the status (a `status` line with no record
    line before it, and a new file) shortly after the request is written, before the record is processed."""

    def __init__(self, g: Guest, image_id: str, noise: bool = False, result: str = "applied") -> None:
        super().__init__(daemon=True)
        self.spool = g.at(gp.SPOOL)
        self.status = g.at(gp.STATUS)
        self.state = g.at(STATE)
        self.image_id, self.noise, self.result = image_id, noise, result
        self.stop = False
        self.processed = 0

    def _status(self, result: str, image: Optional[str]) -> None:
        tmp = self.status.with_name(".s.tmp")
        tmp.write_text(json.dumps({"image_id": image, "scenario": None, "result": result}, separators=(",", ":")), encoding="utf-8")
        tmp.replace(self.status)
        self._log({"event": "status", "image_id": image, "result": result})

    def _log(self, rec: Dict[str, Any]) -> None:
        with open(str(self.state / "ota-lite.jsonl"), "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True, separators=(",", ":")) + "\n")

    def run(self) -> None:
        mark_file = self.state / "processed"
        while not self.stop:
            if self.spool.exists():
                mark = "sha256:" + sha(self.spool.read_bytes())
                if self.noise:
                    self.noise = False
                    time.sleep(0.3)
                    self._status("applied", "sha256:" + "99" * 32)            # a rewrite that is not this record's answer
                    time.sleep(1.5)
                if not mark_file.exists() or mark_file.read_text(encoding="utf-8") != mark:
                    mark_file.write_text(mark, encoding="utf-8")
                    self._log({"event": "record", "mark": mark})
                    self.processed += 1
                    self._status(self.result, self.image_id)
            time.sleep(0.1)


def _call(fn: Any, *args: Any, **kw: Any) -> Any:
    """`fn` with the keyword arguments it takes: another copy of the tool (SDV_G2_GUEST) may take fewer, and its text is then run."""
    import inspect
    names = inspect.signature(fn).parameters
    return fn(*args, **{k: v for k, v in kw.items() if k in names})


def _request(g: Guest, image_id: str, wait: int = 20, record: Optional[bytes] = None) -> "subprocess.CompletedProcess[bytes]":
    """The tool's own request text with the guest's paths put under `fs`, run by sh; python3 is a stand-in that clears the mark."""
    py = g.stub("python3", 'while [ $# -gt 0 ]; do [ "$1" = "--state" ] && state="$2"; [ "$1" = reprocess ] && cmd=reprocess; shift; done\n'
                '[ "$cmd" = reprocess ] && { echo "reprocess $(ls %s 2>/dev/null | wc -l)" >> "%s"; rm -f "$state/processed"; }\nexit 0\n'
                % (g.at(gp.SPOOL), g.fs / "calls"))
    cmd = _call(gp.request_command, record if record is not None else gp.request_bytes(image_id), spool=str(g.at(gp.SPOOL)),
                spool_tmp=str(g.at(gp.SPOOL).with_name(".desired.json.tmp")), status=str(g.at(gp.STATUS)),
                log=str(g.at(STATE) / "ota-lite.jsonl"), lite="ota_lite.py", state=str(g.at(STATE)), python=str(py), wait=wait)
    assert SH is not None
    return subprocess.run([SH, "-c", cmd], capture_output=True, timeout=90)


def _guest_with_dirs(tmp_path: Path) -> Guest:
    """Installed, tmpfiles made, and the status directory there (a reconcile repair makes it; the tests of the request text do not
    depend on whether tmpfiles.conf lists it, which its own tests check)."""
    g = Guest(tmp_path)
    g.install()
    g.tmpfiles()
    g.at(gp.STATUS).parent.mkdir(parents=True, exist_ok=True)
    return g


@needs_sh
def test_a_request_is_answered_by_the_status_its_own_record_produced_and_prints_it(tmp_path):
    g = _guest_with_dirs(tmp_path)
    image = "sha256:" + "ab" * 32
    u = Updater(g, image)
    u.start()
    try:
        r = _request(g, image)
    finally:
        u.stop = True
        u.join()
    assert r.returncode == 0 and json.loads(r.stdout) == {"image_id": image, "scenario": None, "result": "applied"}
    assert g.at(gp.SPOOL).read_bytes() == gp.request_bytes(image)


@needs_sh
def test_a_status_rewritten_for_another_reason_while_waiting_is_not_taken_for_the_answer(tmp_path):
    """The wait does not end at the first new status file: a rewrite that is not the record's answer (a new file, 0.3 s after
    the request) is not taken for the result of the image requested, which has not been started yet."""
    g = _guest_with_dirs(tmp_path)
    (g.at(gp.STATUS)).write_text('{"image_id":null,"scenario":null,"result":"refused"}', encoding="utf-8")
    image = "sha256:" + "ab" * 32
    u = Updater(g, image, noise=True, result="rolled-back")
    u.start()
    try:
        r = _request(g, image)
    finally:
        u.stop = True
        u.join()
    assert r.returncode == 0 and json.loads(r.stdout) == {"image_id": image, "scenario": None, "result": "rolled-back"}


@needs_sh
def test_the_same_request_twice_is_answered_twice_because_the_mark_is_cleared_after_the_spool_is_emptied(tmp_path):
    """The second request's identical spool record is not skipped as already processed, which would make it wait its whole
    time and exit 3. The stand-in `reprocess` clears the mark; the spool is gone by then, so the updater cannot read the old
    record again before the new one is written."""
    g = _guest_with_dirs(tmp_path)
    image = "sha256:" + "ab" * 32
    u = Updater(g, image)
    u.start()
    try:
        first = _request(g, image, wait=10)
        second = _request(g, image, wait=10)
    finally:
        u.stop = True
        u.join()
    assert first.returncode == 0 and second.returncode == 0 and u.processed == 2
    calls = (g.fs / "calls").read_text(encoding="utf-8").splitlines()
    assert calls == ["reprocess 0", "reprocess 0"]                # the spool file was already removed when the mark was cleared


@needs_sh
def test_the_request_text_exits_three_when_no_answer_comes_four_when_the_spool_cannot_be_written_five_when_the_status_cannot(tmp_path):
    g = _guest_with_dirs(tmp_path)
    image = "sha256:" + "ab" * 32
    r = _request(g, image, wait=2)                                  # no updater at all
    assert r.returncode == 3 and r.stdout == b""
    g2 = Guest(tmp_path / "second") if (tmp_path / "second").mkdir() is None else None
    assert g2 is not None
    r = _request(g2, image, wait=2)                                 # no directories: the spool cannot be written
    assert r.returncode == 4

    class StatusFails(Updater):
        def _status(self, result: str, image: Optional[str]) -> None:
            self._log({"event": "status-error", "error": "No such file or directory"})

    g3 = _guest_with_dirs(tmp_path / "third") if (tmp_path / "third").mkdir() is None else None
    assert g3 is not None
    u = StatusFails(g3, image)
    u.start()
    try:
        r = _request(g3, image, wait=10)
    finally:
        u.stop = True
        u.join()
    assert r.returncode == 5


@needs_sh
def test_the_clock_text_sets_the_clock_only_forward_and_saves_it_through_the_defaults_file(tmp_path):
    """A stand-in `date` and a `fake-hwclock` that fails without FILE in its environment, as the real one does on a read-only /etc."""
    g = Guest(tmp_path)
    log = tmp_path / "log"
    g.stub("date", 'if [ "$1" = "+%%s" ]; then echo "$NOW"; else echo "date $*" >> "%s"; fi\n' % log)
    g.stub("fake-hwclock", '[ -n "$FILE" ] || { echo "cannot write /etc/fake-hwclock.data" >&2; exit 1; }\n'
           'echo "fake-hwclock $* $FILE" >> "%s"\n' % log)
    defaults = tmp_path / "fake-hwclock-defaults"
    defaults.write_text("FILE=/data/fake-hwclock.data\n", encoding="utf-8")
    env = {"PATH": "%s:/usr/bin:/bin" % g.bin}
    r = subprocess.run([SH, "-c", _call(gp.clock_command, 2000, defaults=str(defaults))], env=dict(env, NOW="1000"), capture_output=True, timeout=30)
    assert r.returncode == 0 and r.stdout == b"guest clock set as now: was 1000, now 1000\n"
    assert log.read_text().splitlines() == ["date -u -s @2000", "fake-hwclock save /data/fake-hwclock.data"]
    log.unlink()
    r = subprocess.run([SH, "-c", _call(gp.clock_command, 2000, defaults=str(defaults))], env=dict(env, NOW="3000"), capture_output=True, timeout=30)
    assert r.returncode == 0 and log.read_text().splitlines() == ["fake-hwclock save /data/fake-hwclock.data"]
    assert r.stdout == b"guest clock set as now: already ahead, kept at 3000\n"
    # a defaults file that does not name FILE: the save fails and so does the text (the push stops and says so)
    defaults.write_text("# nothing\n", encoding="utf-8")
    r = subprocess.run([SH, "-c", _call(gp.clock_command, 2000, defaults=str(defaults))], env=dict(env, NOW="3000"), capture_output=True, timeout=30)
    assert r.returncode == 1
    # a `date -u -s` that fails ends the text before it saves a time it did not set
    g.stub("date", 'if [ "$1" = "+%s" ]; then echo 1; else exit 1; fi\n')
    defaults.write_text("FILE=/data/fake-hwclock.data\n", encoding="utf-8")
    log.unlink()
    r = subprocess.run([SH, "-c", _call(gp.clock_command, 2000, defaults=str(defaults))], env=dict(env), capture_output=True, timeout=30)
    assert r.returncode == 1 and not log.exists()


@needs_sh
def test_the_clock_text_leaves_the_clock_alone_only_when_the_time_state_reads_orin(tmp_path):
    g = Guest(tmp_path)
    log = tmp_path / "log"
    g.stub("date", 'if [ "$1" = "+%%s" ]; then echo "$NOW"; else echo "date $*" >> "%s"; fi\n' % log)
    g.stub("fake-hwclock", 'echo "fake-hwclock $* $FILE" >> "%s"\n' % log)
    defaults = tmp_path / "fake-hwclock-defaults"
    defaults.write_text("FILE=/data/fake-hwclock.data\n", encoding="utf-8")
    state = tmp_path / "state"
    env = {"PATH": "%s:/usr/bin:/bin" % g.bin, "NOW": "1000"}

    def run() -> "subprocess.CompletedProcess[bytes]":
        if log.exists():
            log.unlink()
        return subprocess.run([str(SH), "-c", _call(gp.clock_command, 2000, defaults=str(defaults), state=str(state))], env=env,
                              capture_output=True, timeout=30)

    state.write_text("orin\n", encoding="utf-8")                  # synchronised to the Orin: no `date -s`, the save still runs
    r = run()
    assert r.returncode == 0 and r.stdout == b"guest clock left alone: synchronised to the Orin\n"
    assert log.read_text().splitlines() == ["fake-hwclock save /data/fake-hwclock.data"]
    for word in ("none\n", "own\n", "network\n", "", "\n", "orin extra\n", "ORIN\n", "orin2\n"):
        state.write_text(word, encoding="utf-8")                  # every other word: set as now
        r = run()
        assert r.returncode == 0 and r.stdout == b"guest clock set as now: was 1000, now 1000\n", word
        assert log.read_text().splitlines()[0] == "date -u -s @2000", word
    state.unlink()                                                # absent
    r = run()
    assert r.returncode == 0 and r.stdout.startswith(b"guest clock set as now") and log.read_text().splitlines()[0] == "date -u -s @2000"
    state.mkdir()                                                 # unreadable as a file (a directory)
    r = run()
    assert r.returncode == 0 and r.stdout.startswith(b"guest clock set as now") and log.read_text().splitlines()[0] == "date -u -s @2000"


@needs_sh
def test_the_updaters_script_with_no_manifest_ends_at_once_and_with_one_starts_the_updater_with_the_roles_arguments(tmp_path):
    g = _guest_with_dirs(tmp_path)
    made = tmp_path / "made"
    g.stub("systemd-tmpfiles", 'echo "tmpfiles $*" >> "%s"\n' % made)
    g.stub("python3", 'echo "python $*" >> "%s"\n' % made)
    script = (GUEST / "ota-run.sh").read_text(encoding="utf-8").replace("/usr/bin/python3", str(g.bin / "python3"))
    script = script.replace("/data/", str(g.at("/data")) + "/").replace("PYTHONPATH=/opt/sdv/py", "PYTHONPATH=x")
    env = {"PATH": "%s:/usr/bin:/bin" % g.bin}
    assert subprocess.run([SH, "-c", script], env=env, timeout=30).returncode == 0
    assert "python" not in made.read_text(encoding="utf-8")
    g.at(gp.MANIFEST).write_text("{}", encoding="utf-8")
    assert subprocess.run([SH, "-c", script], env=env, timeout=30).returncode == 0
    last = made.read_text(encoding="utf-8").splitlines()[-1]
    assert last.startswith("python -B ") and " run --manifest " in last and "--host-role pi4-linux --arch arm64 --state " in last
    assert "--feed-peer" not in last                              # no time source on /data: the feeder's address is not known
    sources = g.at("/data") / "chrony" / "sources" / "orin.sources"
    sources.parent.mkdir(parents=True)
    sources.write_text("# the Orin\nserver 127.0.0.4 iburst minpoll 4 maxpoll 6\n", encoding="utf-8")
    assert subprocess.run([SH, "-c", script], env=env, timeout=30).returncode == 0
    last = made.read_text(encoding="utf-8").splitlines()[-1]
    assert last.endswith(" --feed-peer 127.0.0.4")
    assert lite.build_parser().parse_args(last.split()[last.split().index("run"):]).feed_peer == "127.0.0.4"


# --- a signed push ---------------------------------------------------------------------------------------------------------------

class Release:
    """A key made for the test, and statements for the guest signed with it."""

    def __init__(self, tmp_path: Path, name: str = "k") -> None:
        self.dir, self.name = tmp_path, name
        self.key, self.pub = tmp_path / (name + ".pem"), tmp_path / (name + ".pub.pem")
        signing._openssl("genpkey", "-algorithm", "ed25519", "-out", str(self.key))
        signing._openssl("pkey", "-in", str(self.key), "-pubout", "-out", str(self.pub))

    def word(self, kind: str = "release") -> bytes:
        return ("%s %s\n" % (kind, gp.release.key_pin(self.pub))).encode()

    def files(self, image: str, version: str = "1.0.0", seq: int = 1, **over: Any) -> Tuple[Path, Path, Path]:
        vss = "sha256:" + sha((REPO / "sdv" / "apps" / "vehicle-view" / "appstate.vss.json").read_bytes())
        st = json.loads((signing.FIX / "statement.json").read_text(encoding="utf-8"))
        st.update(app=gp.APP, version=version, image_id=image, host_role=gp.HOST_ROLE, arch=gp.ARCH, allowed_scenarios=["none"], sequence=seq,
                  compat={"vss_generation_digest": vss, "ota_lite_min": "1.2.0"})
        st.update(over)
        if st.get("test") is True:
            del st["cloud_gate"]
        data = gp.release.canonical(st)
        f = self.dir / ("%s-%d.json" % (self.name, seq))
        f.write_bytes(data)
        f.with_suffix(".sig").write_bytes(gp.release.sign_bytes(data, self.key))
        return f, f.with_suffix(".sig"), self.pub


@signing.needs_openssl
def test_a_guest_takes_no_push_without_a_statement_under_its_own_key_from_the_first_push_on(tmp_path):
    """A guest that was just installed refuses an image without a statement, and a key it was not made with."""
    tar = tmp_path / "v.tar"
    image = make_tar(tar)
    r, other = Release(tmp_path), Release(tmp_path, "k2")
    none, own = FakeGuest(), FakeGuest()
    del none.files[KEY_FILE]
    own.files[KEY_FILE] = r.word()

    def refused(guest: FakeGuest, match: str, **kw: Any) -> None:
        with pytest.raises(gp.PushError, match=match):
            gp.do_push(remote(guest), tar, "1.0.0", True, print, tmp_path, lambda: 1_797_292_800.0, **kw)
        assert set(guest.kinds()) == {"read-key"} and gp.MANIFEST not in guest.files
    refused(none, "given no key", bench=True)
    refused(none, "given no key", signing=r.files(image))
    refused(own, "signed updates only", bench=True)
    refused(own, "installed with another key", signing=other.files(image))
    refused(own, "installed with another key", signing=r.files(image, seq=2, test=True))
    refused(FakeGuest(), "takes no signed push", signing=r.files(image))
    for bad in (b"release\n", b"bench", b"bench\nbench\n", b"release sha256:" + b"A" * 64 + b"\n", b"\n"):
        own.files[KEY_FILE] = bad
        refused(own, "key file is refused", signing=r.files(image))


@signing.needs_openssl
def test_the_install_gives_the_guest_its_key_once_and_a_release_key_only_when_the_repository_names_it(tmp_path):
    r, other, out = Release(tmp_path), Release(tmp_path, "k2"), []  # type: ignore[var-annotated]
    pin = tmp_path / "release-key.pin"
    pin.write_text("unset\n")

    def install(guest: FakeGuest, key: Optional[str] = None, pub: Optional[Path] = None) -> Dict[str, bytes]:
        gp.do_install(remote(guest), None, None, out.append, REPO, lambda: 1_797_292_800.0, key=key, pub=pub, release_pin=pin)
        with tarfile.open(fileobj=io.BytesIO(guest.files["__install__"])) as tf:
            got = {m.name: tf.extractfile(m).read() for m in tf if m.name.startswith("keys/")}  # type: ignore[union-attr]
        guest.files.update({gp.ROOT + "/" + k: v for k, v in got.items()})
        return got

    def refused(guest: FakeGuest, match: str, *a: Any) -> None:
        before = dict(guest.files)
        with pytest.raises(gp.PushError, match=match):
            install(guest, *a)
        assert guest.files == before and "unpack" not in guest.kinds()
    new = FakeGuest()
    del new.files[KEY_FILE]
    refused(new, "no key yet")
    refused(new, "release-key.pin is unset", "release", r.pub)
    pin.write_text(gp.release.key_pin(r.pub) + "\n")
    refused(new, "not the key that release-key.pin names", "release", other.pub)
    refused(new, "is the release key", "test", r.pub)
    refused(new, "cannot be read|refused", "test", tmp_path / "absent")
    held = FakeGuest()                                  # a guest from before: its manifest pinned a key at its first push
    del held.files[KEY_FILE]
    held.files[gp.MANIFEST] = json.dumps({"components": [], "scenarios": [], "ota": {"release_key": {"pin": "sha256:" + "5" * 64}}}).encode()
    refused(held, "manifest pins another key", "release", r.pub)
    refused(held, "manifest pins another key", "bench")
    assert install(new, "release", r.pub) == {"keys/word": r.word(), "keys/release.pub.pem": r.pub.read_bytes()}
    assert out[-1] == "the guest takes images with a statement under this release key only"
    assert install(new) == {} and new.files[KEY_FILE] == r.word()           # a later install leaves it
    assert install(new, "release", r.pub)["keys/word"] == r.word()
    new.calls.clear()
    for a in (("test", other.pub), ("bench", None)):
        refused(new, "another key or for another use", *a)
    assert install(FakeGuest(), "bench") == {"keys/word": b"bench\n"}


def test_a_guest_that_takes_the_cars_word_is_not_installed_for_a_bench(tmp_path):
    binary = tmp_path / "sdv-hold"
    binary.write_bytes(b"\x7fELF")
    hold = (binary, tmp_path / "hold.key", "192.0.2.30:7000")
    new, has = FakeGuest(), FakeGuest()
    del new.files[KEY_FILE], has.files[KEY_FILE]
    has.files[gp.ROOT + "/hold/vehicle"] = b"192.0.2.30:7000\n"
    for guest, key, h in ((new, "bench", hold), (has, "bench", None), (FakeGuest(), None, hold)):    # the last: a bench's guest from before
        with pytest.raises(gp.PushError, match="no bench's"):
            gp.do_install(remote(guest), None, None, print, REPO, lambda: 1_797_292_800.0, hold=h, key=key)
        assert "unpack" not in guest.kinds()
    assert not (tmp_path / "hold.key").exists()


@signing.needs_openssl
def test_the_guests_updater_refuses_a_manifest_that_does_not_fit_the_key_the_guest_was_installed_with(tmp_path):
    """What holds when a manifest came by another way than the push: the updater reads the key file itself, at every start."""
    r, other = Release(tmp_path), Release(tmp_path, "k2")
    image = "sha256:" + "3" * 64

    def signed(k: Release, kind: str) -> Dict[str, Any]:
        return gp.build_manifest(None, "1.0.0", image, "sha256:" + "0" * 64, "2026-12-19",
                                 gp.Signed(b"", b"", b"", gp.release.key_pin(k.pub), kind), kind == "test")
    unsigned = gp.build_manifest(None, "1.0.0", image, "sha256:" + "0" * 64, "2026-12-19", bench=True)
    listed = signed(r, "release")
    listed["ota"]["listed"] = "as-listed"
    word, manifest = tmp_path / "word", tmp_path / "manifest.json"
    p = ["reconcile", "--check", "--host-role", gp.HOST_ROLE, "--arch", gp.ARCH, "--state", str(tmp_path / "state"), "--manifest", str(manifest),
         "--status-dir", str(tmp_path / "status"), "--key-word", str(word)]
    (tmp_path / "state").mkdir()

    def starts(m: Dict[str, Any], text: Optional[bytes]) -> bool:
        manifest.write_text(json.dumps(m), encoding="utf-8")
        word.unlink(missing_ok=True)
        if text is not None:
            word.write_bytes(text)
        return int(lite.main(p)) == 0
    assert starts(signed(r, "release"), r.word()) and starts(signed(r, "test"), r.word("test")) and starts(unsigned, b"bench\n")
    for m, text in ((signed(r, "release"), None), (unsigned, None), (unsigned, r.word()), (signed(other, "release"), r.word()),
                    (signed(r, "test"), r.word()), (signed(r, "release"), r.word("test")), (signed(r, "test"), b"bench\n"),
                    (listed, r.word()), (signed(r, "release"), r.word() + b"x"), (signed(r, "release"), b"\xff\n")):
        assert not starts(m, text), (m.get("ota"), text)
    line = [ln for ln in (GUEST / "ota-run.sh").read_text(encoding="utf-8").splitlines() if "ota_lite.py run" in ln and not ln.startswith("#")]
    assert len(line) == 1 and " --key-word %s " % KEY_FILE in line[0]


@signing.needs_openssl
def test_a_signed_push_takes_the_guests_key_and_brings_the_statement_before_the_manifest_that_asks_for_it(tmp_path):
    tar = tmp_path / "v.tar"
    image = make_tar(tar)
    r, guest = Release(tmp_path), FakeGuest()
    guest.files[KEY_FILE] = r.word()
    out: List[str] = []
    files = r.files(image)
    work = tmp_path / "w"
    work.mkdir()
    assert gp.do_push(remote(guest), tar, "1.0.0", True, out.append, work, lambda: 1_797_292_800.0, signing=files) == 0
    m = json.loads(guest.files[gp.MANIFEST])
    assert m["ota"] == {"statements": {"via": "dir", "path": gp.STATEMENTS}, "listed": "signed",
                        "release_key": {"pub": gp.KEYS + "/release.pub.pem", "pin": gp.release.key_pin(r.pub)},
                        "parked": "held", "vehicle": {"file": gp.VEHICLE_FILE, "drive_inhibited": True}} and m["serves_no_speed"] is True
    hexd = image.split(":")[1]
    assert guest.files["%s/%s.json" % (gp.STATEMENTS, hexd)] == files[0].read_bytes()
    assert guest.files["%s/%s.sig" % (gp.STATEMENTS, hexd)] == files[1].read_bytes()
    copies = [d for k, d in guest.calls if k == "scp"]
    assert copies[-1] == gp.MANIFEST + ".new" and len(copies) == 5
    # a push without a statement, or under another key, is refused before anything changes
    before, n = dict(guest.files), len(guest.calls)
    tar2 = tmp_path / "v2.tar"
    image2 = make_tar(tar2, "b")
    with pytest.raises(gp.PushError, match="signed updates only"):
        push(guest, tmp_path, tar2, "1.0.1")
    with pytest.raises(gp.PushError, match="installed with another key"):
        gp.do_push(remote(guest), tar2, "1.0.1", True, out.append, work, lambda: 1_797_292_800.0,
                   signing=Release(tmp_path, "k2").files(image2, "1.0.1", 2))
    assert guest.files == before and [k for k, _d in guest.calls[n:]] == ["read-key"] * 2


@signing.needs_openssl
@pytest.mark.parametrize("over, word", [
    ({"image_id": "sha256:" + "9" * 64}, "image_id"), ({"version": "1.0.1"}, "version"), ({"app": "other"}, "app"),
    ({"host_role": "orin", "compat": {"l4t": "R39.2.1", "vss_generation_digest": "sha256:" + "7" * 64, "ota_lite_min": "1.2.0"}}, "host_role"),
    ({"allowed_scenarios": ["20990101-sigsim-42"]}, "allowed_scenarios"), ({"not_after": "2020-01-01T00:00:00Z"}, "refused")])
def test_a_statement_for_another_push_reaches_no_guest(tmp_path, over, word):
    tar = tmp_path / "v.tar"
    image = make_tar(tar)
    guest = FakeGuest()
    with pytest.raises(gp.PushError, match=word):
        gp.do_push(remote(guest), tar, "1.0.0", True, print, tmp_path, lambda: 1_797_292_800.0, signing=Release(tmp_path).files(image, **over))
    assert guest.calls == []


@pytest.mark.parametrize("words, said", [
    ([], "give --statement"), (["--statement", "s"], "give --statement"), (["--statement", "s", "--signature", "g"], "give --statement"),
    (["--unsigned", "--statement", "s"], "give --statement"), (["--unsigned"], "for a bench only"),
    (["--unsigned", "--statement", "s", "--signature", "g", "--public-key", "k"], "give --statement"),
    (["--statement", "s", "--signature", "g", "--public-key", "k", "--bench", "--no-request"], "--bench is for")])
def test_a_push_without_a_statement_has_to_be_asked_for(tmp_path, capsys, words, said):
    tar = tmp_path / "v.tar"
    make_tar(tar)
    guest = FakeGuest()
    assert gp.main(["push", "--guest", ADDR, "--tar", str(tar), "--version", "1.0.0", *words], runner=guest) == 2
    got = capsys.readouterr()
    assert guest.calls == [] and said in got.err + got.out


@needs_sh
@signing.needs_openssl
@pytest.mark.parametrize("time_word, writes, bench, changed, result, step", [
    ("orin", True, True, False, "applied", None), ("orin", False, True, False, "refused", "may-run"),
    ("own", True, True, False, "refused", "may-run"), ("orin", True, False, False, "refused", "may-run"),
    ("orin", True, True, True, "refused", "statement")])
def test_the_guests_updater_switches_only_to_the_signed_image(tmp_path, time_word, writes, bench, changed, result, step):
    """What a signed push leaves on the guest, run by the installed layout's updater on a stand-in Docker. The vehicle's file is
    vehicle_standin.py's; without it nothing says that the vehicle cannot be driven, and without the manifest's `bench` its word
    counts for nothing: the
    updater refuses."""
    import test_sdv_ota as base
    ota = types_namespace(base)
    g = Guest(tmp_path)
    g.install()
    g.tmpfiles()
    (tmp_path / "h").mkdir()
    host = base.Host(ota, tmp_path / "h")
    img = base.make_image("g2", "arm64")
    tar = g.at(gp.IMAGES) / "vehicle-view-1.0.0.tar"
    tar_bytes = base.save_tar(tar, img)
    host.versions[img.image_id] = "1.0.0"
    host.fields = ota.health.leaf_fields(gp.APP)[1]
    r = Release(tmp_path)
    s = gp.read_signed(*r.files(img.image_id, **({"test": True} if bench else {})), "1.0.0", img.image_id, 1_797_292_800.0)
    m = gp.build_manifest(None, "1.0.0", img.image_id, "sha256:" + sha(tar_bytes), "2026-12-19", s, bench)
    m["components"][0]["pull"]["tar_path"] = str(tar)
    m["ota"]["statements"]["path"], m["ota"][s.kind + "_key"]["pub"] = str(g.at(gp.STATEMENTS)), str(r.pub)
    m["ota"]["vehicle"]["file"] = str(g.at(gp.VEHICLE_FILE))
    g.at(gp.MANIFEST).write_text(json.dumps(m), encoding="utf-8")
    kept = g.at(gp.STATEMENTS) / (img.image_id.split(":")[1] + ".json")
    kept.write_bytes(s.data.replace(b'"sequence":1', b'"sequence":2') if changed else s.data)
    kept.with_suffix(".sig").write_bytes(s.sig)
    time_state = tmp_path / "time-state"
    time_state.write_text(time_word)
    spool_dir, status_dir, home = g.at(gp.SPOOL).parent, g.at(gp.STATUS).parent, g.at(STATE)
    (spool_dir / "desired.json").write_bytes(gp.request_bytes(img.image_id))
    g.at(gp.ARMED).touch()
    standin = _load("vehicle_standin_for_guest_push", OTA_DIR / "vehicle_standin.py", OTA_DIR)

    def vehicle() -> None:
        if writes:
            standin.write(g.at(gp.VEHICLE_FILE), standin.state(host.clock.time(), host.clock.mono(), None, status_dir, False))

    def sleep(seconds: float) -> None:
        host.clock.sleep(seconds)
        vehicle()
    vehicle()
    args = ["run", "--once", "--manifest", str(g.at(gp.MANIFEST)), "--host-role", gp.HOST_ROLE, "--arch", gp.ARCH, "--state", str(home),
            "--spool-dir", str(spool_dir), "--status-dir", str(status_dir), "--runtime-dir", str(g.at("/run/sdv-local/ota")),
            "--docker-config", str(g.at("/run/sdv-local/ota/docker")), "--marker", str(tmp_path / "twin-control"),
            "--lock", str(g.at(lite.SCENARIO_LOCK)), "--registry-file", str(host.registry_file), "--home", str(host.home),
            "--armed-marker", str(g.at(gp.ARMED)), "--measurement-marker", str(tmp_path / "measurement"), "--time-state", str(time_state),
            "--vss-gen", str(g.at("/data/sdv/signals/appstate.vss.json"))]
    assert lite.main(args, docker=host.docker, source_factory=lambda: host.source, clock=host.clock.mono, wall=host.clock.time,
                     sleep=sleep, hook=host.hook) == 0
    log = [json.loads(ln) for ln in (home / "ota-lite.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [e["step"] for e in log if e["event"] == "refused"] == ([] if step is None else [step])
    assert json.loads((status_dir / "status.json").read_text(encoding="utf-8"))["result"] == result
    assert (len(host.started()) > 0) == (result == "applied")
    assert not (status_dir / "drive-request.json").exists()


@needs_sh
def test_the_bench_command_plays_the_vehicle_only_while_the_request_runs(tmp_path):
    armed, vehicle, standin = tmp_path / "armed", tmp_path / "vehicle.json", tmp_path / "vehicle_standin.py"

    def command(inner: str, seconds: int = 60) -> str:
        shutil.copyfile(str(OTA_DIR / "vehicle_standin.py"), str(standin))      # as the push copies it, for this request
        return gp.bench_command(inner, seconds, str(armed), str(vehicle), str(standin), sys.executable, str(OTA_DIR))

    def run(inner: str) -> "subprocess.CompletedProcess[bytes]":
        return subprocess.run([str(SH), "-c", command(inner)], capture_output=True, timeout=60)

    def left() -> List[Path]:
        return [f for f in (armed, vehicle, standin) if f.exists()]
    wait = "i=0; while [ ! -s %s ] && [ $i -lt 40 ]; do sleep 0.5; i=$((i+1)); done; " % vehicle
    for rc in (0, 3):
        r = run(wait + "[ -e %s ] && cat %s; exit %d" % (armed, vehicle, rc))
        assert r.returncode == rc and json.loads(r.stdout)["source"] == "stand-in" and left() == []
    armed.write_text("the owner's")                                 # somebody armed it: not ours to use, nor to remove
    r = run("echo ran")
    assert r.returncode == 7 and r.stdout == b"" and left() == [armed]
    armed.unlink()
    # killed hard (the connection lost its shell): what was set up goes when the stand-in's time is over
    held = subprocess.Popen([str(SH), "-c", command("sleep 1000 & echo $!; wait", 4)], stdout=subprocess.PIPE)
    assert held.stdout is not None
    inner = int(held.stdout.readline())
    end = time.monotonic() + 30.0
    while not vehicle.exists() and time.monotonic() < end:
        time.sleep(0.05)
    held.kill()
    held.wait()
    os.kill(inner, signal.SIGKILL)
    assert left() == [armed, vehicle, standin]
    while left() and time.monotonic() < end:
        time.sleep(0.1)
    assert left() == []


@signing.needs_openssl
def test_a_bench_push_brings_the_stand_in_and_the_next_push_takes_the_bench_away(tmp_path):
    """No guest image and no install carries the stand-in: the bench's request does, and the manifest's `bench` lasts until a
    signed push without it."""
    assert not [d for _s, d in gp.INSTALL_FILES if "standin" in d]
    tar, tar2 = tmp_path / "v.tar", tmp_path / "v2.tar"
    image, image2 = make_tar(tar), make_tar(tar2, "b")
    r, out, seen = Release(tmp_path), [], []  # type: ignore[var-annotated]

    class Bench(FakeGuest):
        def __call__(self, argv: List[str], data: Optional[bytes], timeout: float) -> Any:
            cmd = argv[-1]
            if cmd.startswith("[ ! -e "):                            # the wrapped request: answered as the plain one is
                seen.append(gp.STANDIN in self.files)
                assert "--file %s" % gp.VEHICLE_FILE in cmd and cmd.endswith(gp.request_command(gp.request_bytes(image)))
                return super().__call__(argv[:-1] + [gp.request_command(gp.request_bytes(image))], data, timeout)
            return super().__call__(argv, data, timeout)
    guest = Bench()
    guest.files[KEY_FILE] = r.word("test")
    now = 1_797_292_800.0
    assert gp.do_push(remote(guest), tar, "1.0.0", True, out.append, tmp_path, lambda: now, signing=r.files(image, test=True), bench=True) == 0
    assert seen == [True] and guest.files[gp.STANDIN] == (OTA_DIR / "vehicle_standin.py").read_bytes()
    assert json.loads(guest.files[gp.MANIFEST])["ota"]["vehicle"] == {"file": gp.VEHICLE_FILE, "drive_inhibited": True, "bench": True}
    assert not [ln for ln in out if "PINS" in ln]                                   # the install gave the key, not this push
    with pytest.raises(gp.PushError, match="a stand-in's word is for a bench"):    # a release key and a bench do not go together
        gp.build_manifest(None, "1.0.0", image, "sha256:" + "0" * 64, "2026-12-19",
                          gp.Signed(b"", b"", b"", gp.release.key_pin(r.pub), "release"), True)
    assert gp.do_push(remote(guest), tar2, "1.0.1", True, out.append, tmp_path, lambda: now, signing=r.files(image2, "1.0.1", 2, test=True)) == 0
    assert "bench" not in json.loads(guest.files[gp.MANIFEST])["ota"]["vehicle"] and seen == [True]
