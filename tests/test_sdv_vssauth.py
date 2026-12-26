"""tests of sdv/vssauth: the table, the token tool, the launcher, and the switch in each place that starts a client.

Keys and tokens are made at test time under tmp_path; none is in the repo. The tests marked `broker` run the pinned databroker
and clients by the image IDs already in the local store, in containers of their own names with no network but the databroker's
own loopback, and never pull. They are opt-in, SDV_VSSAUTH_DOCKER=1, and fail (never skip) when it is set and an image is absent.

Does not demonstrate: the arm64 images, a run on the Orin, or any timing.
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import time
import types
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, List, Tuple

import pytest

REPO = Path(__file__).resolve().parents[1]
for _p in ("sdv/vssauth", "sdv/stack", "sdv/ota", "sdv/aaos"):
    if str(REPO / _p) not in sys.path:
        sys.path.insert(0, str(REPO / _p))
import access  # noqa: E402
import attribution as attr  # noqa: E402
import ota_lite  # noqa: E402
import stack  # noqa: E402
import token_run  # noqa: E402
import vhal_launch  # noqa: E402
import vss_auth  # noqa: E402

IMAGES = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))
GEN = REPO / "sdv-out" / "gen"
RECORDING = Path("~/sdv-recordings/20260930-sigsim-1/sigsim.log").expanduser()
posix = pytest.mark.skipif(os.name != "posix", reason="modes and the stack are POSIX's")
openssl = pytest.mark.skipif(shutil.which("openssl") is None or vss_auth.release.openssl_problem() is not None, reason="needs OpenSSL >= 3.0")
generated = pytest.mark.skipif(not (GEN / "vss-databroker.json").is_file(), reason="needs sdv-out/gen")
LEAVES = [access.SPEED, access.HAZARD, access.V]
WITNESSED = [access.SPEED, access.V]         # what the CAN provider writes, as the stack asks the witness for


@pytest.fixture(autouse=True)
def _off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SDV_VSS_AUTH", raising=False)
    monkeypatch.delenv("SDV_VSS_TOKEN_FILE", raising=False)


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Path:
    d = tmp_path_factory.mktemp("auth") / "dep"
    vss_auth.make(d, "vcan")
    return d


# --- the table ---------------------------------------------------------------------------------------------------------

def catalogue() -> List[str]:
    files = (GEN / "vss-databroker.json", stack.DRIVE_CATALOGUE)
    return [leaf for f in files for leaf in attr.leaf_nodes(json.loads(f.read_text(encoding="utf-8")))]


@generated
def test_the_table_holds_its_rules() -> None:
    assert access.problems(catalogue()) == []


@generated
def test_each_component_may_write_what_the_stack_says_it_writes_and_no_more() -> None:
    leaves = catalogue()
    mapping = json.loads((GEN / "vss-can-mapping.json").read_text(encoding="utf-8"))
    can = {p for p in attr.leaf_nodes(mapping) if "dbc2vss" in attr.leaf_nodes(mapping)[p]}
    assert access.allowed(attr.CAN_PROVIDER, "provide", leaves) == can
    mock = set(attr.mock_paths(stack.MOCK_FILE.read_text(encoding="utf-8")))
    assert access.allowed(attr.MOCK_PROVIDER, "provide", leaves) == mock
    sys.path.insert(0, str(REPO / "sdv" / "rosvss"))
    try:
        import mapping as ros
    finally:
        sys.path.remove(str(REPO / "sdv" / "rosvss"))
    writes = set().union(*(set(v) for v in ros.WRITE_SETS.values()))
    assert access.allowed(attr.FEEDER, "provide", leaves) == writes
    assert access.allowed("twin-connector", "read", leaves) >= set(attr.ALLOWLIST_V1)


@generated
def test_the_readers_of_a_run_may_read_what_they_ask_for_and_no_more() -> None:
    leaves = catalogue()
    recorded = set(attr.SLOT_PATHS) | {access.SPEED, access.HAZARD, attr.WHEELBASE} | set(stack.rc.hazard_module().LEAF_PATHS)
    assert access.allowed(attr.RECORDER, "read", leaves) == recorded
    written = {p for c in (attr.CAN_PROVIDER, attr.FEEDER, attr.BRIDGE) for p in access.allowed(c, "provide", leaves)}
    assert access.allowed(stack.WITNESS, "read", leaves) == written - {access.PARK_SOURCE}        # the mark is not witnessed


def test_the_apps_beside_the_catalogue_write_their_own_signals_only() -> None:
    own = set(attr.leaf_nodes(json.loads((REPO / "sdv/apps/overspeed-warning/appstate.vss.json").read_text(encoding="utf-8"))))
    assert access.allowed("overspeed-warning", "provide", own | {access.SPEED, access.HAZARD}) == own
    src = (REPO / "sdv/cpp/cockpitpush/sdv_cockpit_push.cpp").read_text(encoding="utf-8")
    asked = set(re.findall(r'const char\* const P_[A-Z]+ = "([^"]+)"', src))
    assert len(asked) == 3 and asked <= access.allowed("cockpit-push", "read", own)
    asked = set(re.findall(r'"(Vehicle[.][^"]+)"', (REPO / "sdv/cpp/display/record.cpp").read_text(encoding="utf-8")))
    assert asked == set(access.ACCESS["display-egress"]["read"])


@generated
@pytest.mark.parametrize("change, rule", [
    ({"hard-brake-hazard": {"class": "app", "feeds": ("vcan",), "provide": (access.V,)}}, "P4"),
    ({"hard-brake-hazard": {"class": "app", "feeds": ("vcan",), "provide": (access.HAZARD,), "actuate": (access.HAZARD,)}}, "P5"),
    ({"car-state": {"class": "platform", "feeds": ("vcan",), "provide": (access.SPEED,)}}, "P3"),
    ({"aaos-tap": {"class": "platform", "feeds": ("vcan",), "read": ("Vehicle.Cabin.Door.Row2",)}}, "P2"),
    ({"aaos-tap": {"class": "platform", "feeds": ("vcan",), "read": ("Vehicle.NoSuch",)}}, "P1"),
])
def test_a_table_that_breaks_a_rule_is_named(change: Dict[str, Any], rule: str) -> None:
    assert any(p.startswith(rule) for p in access.problems(catalogue(), dict(access.ACCESS, **change)))


def test_the_readme_holds_the_table() -> None:
    assert vss_auth.table() in (REPO / "sdv" / "vssauth" / "README.md").read_text(encoding="utf-8")


# --- the tool ------------------------------------------------------------------------------------------------------------

def body(d: Path, comp: str) -> Dict[str, Any]:
    return dict(token_run.claims(token_run.read_token(str(d / comp / "token"))))


@posix
@openssl
def test_make_writes_one_token_a_component_and_keeps_the_key(made: Path) -> None:
    got = vss_auth.check(made)
    assert got["ends"] - got["issued"] == vss_auth.DEFAULT_HOURS * 3600
    for comp in access.components("vcan"):
        c = body(made, comp)
        assert (c["sub"], c["aud"], c["scope"], c["exp"]) == (comp, ["kuksa.val"], access.scopes(comp), got["ends"])
        assert not (made / comp / "token").read_bytes().endswith(b"\n")         # the CAN provider would send it
    assert not (made / "ros-vss-feeder").exists()
    assert made.stat().st_mode & 0o777 == 0o700 and (made / "issuer" / "key.pem").stat().st_mode & 0o777 == 0o600
    assert sorted(p.name for p in (made / "broker").iterdir()) == ["jwt.pub.pem", "tls.key", "tls.pem"]
    assert sorted(p.name for p in made.iterdir() if p.name not in access.ACCESS) == ["bin", "broker", "deployment.json", "issuer"]
    assert b"PRIVATE" not in (made / "broker" / "jwt.pub.pem").read_bytes()


@posix
@openssl
def test_the_databrokers_certificate_is_this_deployments_and_every_client_has_it_beside_its_token(tmp_path: Path, made: Path) -> None:
    """It names loopback only, is no authority, has no end that a run could meet, and no client is given its key."""
    cert = made / "broker" / "tls.pem"
    text = subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-text"], check=True, capture_output=True, text=True, timeout=60).stdout
    assert "CA:FALSE" in text and "TLS Web Server Authentication" in text and "Not Before: Jan  1 00:00:00 2020" in text and "2099" in text
    assert re.findall(r"(?:DNS|IP Address):[^,\n]+", text) == ["IP Address:127.0.0.1", "IP Address:0:0:0:0:0:0:0:1", "DNS:localhost"]
    for comp in access.components("vcan"):
        assert sorted(p.name for p in (made / comp).iterdir()) == ["broker.pem", "token"]
        assert (made / comp / "broker.pem").read_bytes() == cert.read_bytes()
    vss_auth.make(tmp_path / "b", "vcan")
    assert (tmp_path / "b" / "broker" / "tls.pem").read_bytes() != cert.read_bytes()
    kept = (tmp_path / "b" / "broker" / "tls.pem").read_bytes()
    vss_auth.renew(tmp_path / "b")
    assert (tmp_path / "b" / "broker" / "tls.pem").read_bytes() == kept          # the databroker reads it at its start only


@posix
@openssl
@pytest.mark.parametrize("what, why", [
    ("another certificate at the databroker", "the databroker's certificate is not the deployment's"),
    ("another key", "the databroker's key is not its certificate's"), ("no key", "the databroker's key is not its certificate's"),
    ("another certificate at a client", "car-state: the databroker's certificate beside the token is missing or another"),
    ("none at a client", "car-state: the databroker's certificate beside the token is missing or another"),
    ("before", "from before the databroker had a certificate")])
def test_check_refuses_a_certificate_that_is_not_the_deployments(tmp_path: Path, made: Path, what: str, why: str) -> None:
    d, other = tmp_path / "d", tmp_path / "other"
    vss_auth.make(d, "vcan", 1)
    vss_auth.make(other, "vcan", 1)
    if what == "another certificate at the databroker":
        shutil.copy(str(other / "broker" / "tls.pem"), str(d / "broker" / "tls.pem"))
        with pytest.raises(vss_auth.Refused, match=why):
            vss_auth.renew(d)
    elif what == "another key":
        shutil.copy(str(other / "broker" / "tls.key"), str(d / "broker" / "tls.key"))
    elif what == "no key":
        (d / "broker" / "tls.key").unlink()
    elif what == "another certificate at a client":
        shutil.copy(str(other / "broker" / "tls.pem"), str(d / "car-state" / "broker.pem"))
    elif what == "none at a client":
        (d / "car-state" / "broker.pem").unlink()
    else:
        (d / "deployment.json").write_text('{"feed":"vcan","format":1}\n')
    with pytest.raises(vss_auth.Refused, match=why):
        vss_auth.check(d)


@posix
@openssl
def test_two_deployments_never_share_a_key(tmp_path: Path, made: Path) -> None:
    vss_auth.make(tmp_path / "b", "vcan")
    shutil.copy(str(tmp_path / "b" / "car-state" / "token"), str(tmp_path / "other"))
    assert vss_auth.about(made)["key_pin"] != vss_auth.about(tmp_path / "b")["key_pin"]
    (tmp_path / "b" / "car-state" / "token").write_bytes((made / "car-state" / "token").read_bytes())
    with pytest.raises(vss_auth.Refused, match="car-state: the token is not signed by the deployment's key"):
        vss_auth.check(tmp_path / "b")


@posix
@openssl
def test_check_refuses_an_ended_a_missing_and_a_widened_token(tmp_path: Path) -> None:
    d = tmp_path / "d"
    ends = vss_auth.make(d, "vcan", 1)["ends"]
    with pytest.raises(vss_auth.Refused, match="has ended"):
        vss_auth.check(d, now=ends)
    now = int(time.time())
    (d / "car-state" / "token").write_text(vss_auth.sign_token("car-state", d / "issuer" / "key.pem", now, now + 60, scope="provide"))
    with pytest.raises(vss_auth.Refused, match="car-state: the token's rights are not the table's"):
        vss_auth.check(d)
    (d / "car-state" / "token").unlink()
    with pytest.raises(vss_auth.Refused, match="car-state: the token file cannot be read"):
        vss_auth.check(d)
    os.chmod(str(d), 0o755)
    with pytest.raises(vss_auth.Refused, match="chmod 700"):
        vss_auth.check(d)


@posix
@openssl
def test_renew_keeps_the_key_and_replaces_every_token(tmp_path: Path) -> None:
    d = tmp_path / "d"
    first = vss_auth.make(d, "ros", 1)
    old = {c: (d / c / "token").read_bytes() for c in access.components("ros")}
    second = vss_auth.renew(d, 48)
    assert second["key_pin"] == first["key_pin"] and second["ends"] > first["ends"]
    assert all((d / c / "token").read_bytes() != t for c, t in old.items())
    vss_auth.check(d)


@posix
@openssl
def test_a_lifetime_in_seconds_comes_back_whole(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A vehicle renews for (ends - issued) / 3600 hours at each start: not a second less each time."""
    seconds = next(s for s in range(3601, 90000) if int(s / 3600 * 3600) != s)
    monkeypatch.setattr(vss_auth, "sign_token", lambda *a: "t")
    a = vss_auth.make(tmp_path / "d", "vcan", seconds / 3600)
    for _ in range(3):
        a = vss_auth.renew(tmp_path / "d", float(repr((a["ends"] - a["issued"]) / 3600)))
    assert a["ends"] - a["issued"] == seconds


@openssl
def test_make_refuses_a_repo_an_existing_directory_and_a_long_life(tmp_path: Path) -> None:
    (tmp_path / "w" / ".git").mkdir(parents=True)
    for where, why in ((REPO / "x-auth", "git work tree"), (tmp_path / "w" / "d", "git work tree"),
                       (tmp_path, "directory exists: renew it")):
        with pytest.raises(vss_auth.Refused, match=why):
            vss_auth.make(where, "vcan")
    for hours in (0, -1, 169, float("nan")):
        with pytest.raises(vss_auth.Refused, match="--hours"):
            vss_auth.make(tmp_path / "d", "vcan", hours)
    assert not (tmp_path / "d").exists() and not (REPO / "x-auth").exists()


def test_make_refuses_a_feed_it_does_not_know_and_makes_nothing(tmp_path: Path) -> None:
    with pytest.raises(vss_auth.Refused, match="--feed is one of"):
        vss_auth.make(tmp_path / "d", "can")
    assert not (tmp_path / "d").exists()


@posix
@openssl
def test_an_openssl_older_than_3_is_refused_by_make_and_check_before_it_is_used(tmp_path: Path, made: Path) -> None:
    """The stand-in answers `version` as an old one and is the real one otherwise, so only the look at the version refuses."""
    old = tmp_path / "openssl"
    old.write_text('#!/bin/sh\n[ "$1" != version ] || { echo "OpenSSL 1.1.1w  11 Sep 2023"; exit 0; }\nexec openssl "$@"\n')
    old.chmod(0o755)
    with pytest.raises(vss_auth.Refused, match="older than 3.0"):
        vss_auth.make(tmp_path / "d", "vcan", openssl=str(old))
    assert not (tmp_path / "d").exists()
    with pytest.raises(vss_auth.Refused, match="older than 3.0"):
        vss_auth.check(made, openssl=str(old))


@posix
@openssl
@pytest.mark.parametrize("record", ['[]', '{"format": 3, "feed": "vcan"}', '{"format": 2, "feed": "can"}', '{"feed": "vcan"}'])
def test_a_record_of_another_format_or_feed_is_no_deployment_to_check_or_renew(tmp_path: Path, made: Path, record: str) -> None:
    d = tmp_path / "d"
    shutil.copytree(str(made), str(d))
    os.chmod(str(d), 0o700)
    vss_auth.check(d)                                   # the copy is a deployment until its record is changed
    (d / "deployment.json").write_text(record + "\n", encoding="ascii")
    tokens = {c: (d / c / "token").read_bytes() for c in access.components("vcan")}
    for call in (vss_auth.about, vss_auth.check, vss_auth.renew):
        with pytest.raises(vss_auth.Refused, match="deployment.json is not one of this tool's"):
            call(d)
    assert tokens == {c: (d / c / "token").read_bytes() for c in access.components("vcan")}


@posix
@openssl
@pytest.mark.parametrize("what,why", [("open", "chmod 600"), ("another", "the key is not the deployment's")])
def test_renew_refuses_a_key_open_to_others_and_a_key_that_is_not_the_deployments(tmp_path: Path, what: str, why: str) -> None:
    d = tmp_path / "d"
    vss_auth.make(d, "vcan", 1)
    tokens = {c: (d / c / "token").read_bytes() for c in access.components("vcan")}
    record = (d / "deployment.json").read_bytes()
    key = d / "issuer" / "key.pem"
    if what == "open":
        key.chmod(0o644)
    else:
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)], check=True, capture_output=True, timeout=60)
        key.chmod(0o600)
    with pytest.raises(vss_auth.Refused, match=why):
        vss_auth.renew(d, 48)
    assert tokens == {c: (d / c / "token").read_bytes() for c in access.components("vcan")}
    assert record == (d / "deployment.json").read_bytes()


@posix
@openssl
@pytest.mark.parametrize("what", ["changed", "gone"])
def test_check_refuses_a_launcher_that_is_not_this_trees(tmp_path: Path, what: str) -> None:
    d = tmp_path / "d"
    vss_auth.make(d, "vcan", 1)
    launcher = d / "bin" / "token_run.py"
    assert launcher.read_bytes() == (REPO / "sdv" / "vssauth" / "token_run.py").read_bytes()
    if what == "changed":
        launcher.write_bytes(launcher.read_bytes() + b"\n")
    else:
        launcher.unlink()
    with pytest.raises(vss_auth.Refused, match="the deployment's launcher is not this tree's"):
        vss_auth.check(d)


@posix
@openssl
def test_each_of_two_sets_of_programs_renews_the_deployment_to_its_own_launcher(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The platform's new set starts with the deployment that lies beside both, and after a way back the old one does again."""
    d, mine, other = tmp_path / "d", vss_auth.HERE, tmp_path / "other"
    other.mkdir()
    (other / "token_run.py").write_bytes((mine / "token_run.py").read_bytes() + b"# of the next version\n")
    vss_auth.make(d, "vcan", 1)
    for here in (other, mine):
        monkeypatch.setattr(vss_auth, "HERE", here)
        vss_auth.renew(d, 1)
        vss_auth.check(d)
    assert os.stat(str(d / "bin" / "token_run.py")).st_mode & 0o777 == 0o644 and [p.name for p in (d / "bin").iterdir()] == ["token_run.py"]


@posix
@openssl
def test_the_command_line_never_prints_a_token(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    d = str(tmp_path / "d")
    assert vss_auth.main(["make", d, "--feed", "vcan"]) == 0
    assert vss_auth.main(["renew", d]) == vss_auth.main(["check", d]) == vss_auth.main(["show", d]) == 0
    assert vss_auth.main(["make", d, "--feed", "vcan"]) == 2
    out = "".join(capsys.readouterr())
    assert "refused" in out and "twin-connector: read:" in out and not re.search(r"eyJ|PRIVATE", out)


# --- the launcher --------------------------------------------------------------------------------------------------------

def fake_token(end: int) -> str:
    def b(x: bytes) -> str:
        return base64.urlsafe_b64encode(x).rstrip(b"=").decode()
    return "%s.%s.%s" % (b(b'{"alg":"EdDSA"}'), b(json.dumps({"exp": end}).encode()), b(b"s" * 64))


@pytest.mark.parametrize("content, why", [
    (None, "SDV_VSS_TOKEN_FILE is not set"), ("absent", "cannot be read"), (b"", "holds no token"), (b"a.b", "holds no token"),
    (b"a.b.c\r\n", "holds no token"), (b"a.b.c", "claims cannot be read"), ("ended", "the token ended at"),
    ("no certificate", "the databroker's certificate (broker.pem, beside the token) cannot be read"), ("two certificates", "is not one certificate"),
])
def test_the_launcher_refuses_before_the_program_starts(tmp_path: Path, content: Any, why: str) -> None:
    ran = tmp_path / "ran"
    (tmp_path / "p.py").write_text("open(%r, 'w')" % str(ran))
    env = {k: v for k, v in os.environ.items() if k != "SDV_VSS_TOKEN_FILE"}
    if content is not None:
        env["SDV_VSS_TOKEN_FILE"] = str(tmp_path / "token")
        if content != "absent":
            ends = {"ended": -1, "no certificate": 60, "two certificates": 60}
            (tmp_path / "token").write_bytes(fake_token(int(time.time()) + ends[content]).encode() if content in ends else content)
    if content == "two certificates":
        (tmp_path / "broker.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n" * 2)
    r = subprocess.run([sys.executable, str(REPO / "sdv/vssauth/token_run.py"), str(tmp_path / "p.py")], env=env, capture_output=True, text=True)
    assert r.returncode == token_run.REFUSED and why in r.stderr and r.stderr.count("\n") == 1 and not ran.exists()
    assert "a.b" not in r.stderr and str(tmp_path) not in r.stderr


def test_the_launchers_header_follows_the_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    f = tmp_path / "token"
    f.write_text("a.b.c")
    b = token_run.Bearer(str(f))
    assert b.metadata([("Authorization", "x"), ("k", "v")]) == [("k", "v"), ("authorization", "Bearer a.b.c")]
    f.write_text("d.e.f\n")
    assert b.metadata(None) == [("authorization", "Bearer d.e.f")]
    f.unlink()
    assert b.metadata(None) == b.metadata(None) == []
    assert capsys.readouterr().err.count("calls go out with no token") == 1


@pytest.mark.parametrize("target, ok", [("127.0.0.1:55555", True), ("localhost:1", True), ("[::1]:5", True), ("203.0.113.5:55555", False),
                                        ("127.0.0.1.example:5", False), ("dns:///localhost:5", False)])
def test_a_token_leaves_on_loopback_only(target: str, ok: bool) -> None:
    if ok:
        token_run.loopback(target)
    else:
        with pytest.raises(ValueError, match="not on loopback"):
            token_run.loopback(target)


# --- the switch ----------------------------------------------------------------------------------------------------------

IMG = "sha256:" + "a" * 64
PYTHON_CLIENTS = {attr.MOCK_PROVIDER: "/mockprovider.py", attr.RECORDER: "/app/recorder.py", attr.APP: "/app/app.py"}


def ctx_of(tmp_path: Path, ids: Dict[str, str], in_dir: Path) -> Any:
    return types.SimpleNamespace(images=IMAGES, image_ids=lambda: ids, in_dir=in_dir, recorded=LEAVES, witness_paths=WITNESSED,
                                 components={attr.APP: {"config_digest": IMG}})


def argvs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Dict[str, List[str]]:
    seen: List[List[str]] = []
    monkeypatch.setattr(stack, "docker", lambda *a, **k: seen.append(list(a)))
    names = (attr.DATABROKER, attr.MOCK_PROVIDER, attr.RECORDER, stack.WITNESS, attr.APP, attr.CAN_PROVIDER)
    ctx = ctx_of(tmp_path, {attr.RECORDER: IMG, attr.APP: IMG}, tmp_path / "in")
    for comp in names:
        stack.start(ctx, comp, "dumpfile", tmp_path, "t/r")
    return dict(zip(names, seen))


@posix
def test_off_the_stack_starts_everything_as_before(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    got = argvs(monkeypatch, tmp_path)
    assert not any("vss-auth" in w or "TOKEN" in w or "jwt" in w for a in got.values() for w in a)
    assert "token" not in stack.can_provider_ini() and "root_ca" not in stack.can_provider_ini()
    assert "grpc://" + stack.BROKER in got[attr.CAN_PROVIDER]
    assert not (tmp_path / "vss-auth.json").exists()


@posix
@openssl
def test_a_renewal_is_refused_in_an_open_directory_and_shares_no_file_with_another(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Two renewals at once: the second opens its file for a token while the first has not yet moved its own into place."""
    d = tmp_path / "dep"
    vss_auth.make(d, "vcan", 1)
    d.chmod(0o750)
    with pytest.raises(vss_auth.Refused, match="open to group or others"):
        vss_auth.renew(d, 1)
    d.chmod(0o700)
    replace = os.replace
    inner: List[str] = []

    def slow(a: str, b: str) -> None:
        if not inner:
            inner.append(b)
            vss_auth._write(Path(b), b"the other's", 0o644)
        replace(a, b)
    monkeypatch.setattr(vss_auth.os, "replace", slow)
    vss_auth._write(d / "x", b"mine", 0o644)
    assert (d / "x").read_bytes() == b"mine" and (d / "x").stat().st_mode & 0o777 == 0o644
    assert [p.name for p in d.iterdir() if p.name.startswith(".")] == []


def test_the_launcher_takes_grpcs_own_trace_away(tmp_path: Path) -> None:
    """GRPC_TRACE has gRPC print each call's token. The program's view, with a stand-in for grpc that says what it finds."""
    (tmp_path / "grpc").mkdir()
    (tmp_path / "grpc" / "__init__.py").write_text("import os\nprint([k for k in os.environ if k.startswith('GRPC_')])\nraise SystemExit(3)\n")
    body = base64.urlsafe_b64encode(json.dumps({"exp": int(time.time()) + 60}).encode()).rstrip(b"=").decode()
    (tmp_path / "token").write_text("e30.%s.c2ln" % body)
    (tmp_path / "broker.pem").write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n")
    got = subprocess.run([sys.executable, "-B", str(REPO / "sdv/vssauth/token_run.py"), "x.py"], capture_output=True, text=True, env=dict(
        os.environ, SDV_VSS_TOKEN_FILE=str(tmp_path / "token"), PYTHONPATH=str(tmp_path), GRPC_TRACE="all", GRPC_VERBOSITY="DEBUG"))
    assert (got.returncode, got.stdout) == (3, "[]\n"), got.stderr


@posix
@openssl
def test_a_stack_that_requires_the_checks_starts_with_a_deployment_only(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, made: Path) -> None:
    """Without the word nothing changes; with it no container is started before a deployment is named."""
    started: List[Any] = []
    monkeypatch.setattr(stack, "docker", lambda *a, **k: started.append(a))
    ctx = ctx_of(tmp_path, {}, tmp_path / "in")
    for word in (None, "0"):
        if word is not None:
            monkeypatch.setenv("SDV_VSS_AUTH_REQUIRED", word)
        assert stack.vss_auth_dir() is None
    for word, why in (("1", "token checks are required"), ("", "is 1 or 0"), ("yes", "is 1 or 0")):
        monkeypatch.setenv("SDV_VSS_AUTH_REQUIRED", word)
        with pytest.raises(stack.StackError, match=why):
            stack.can_provider_ini()                    # staged before the first start
        with pytest.raises(stack.StackError, match=why):
            stack.start(ctx, attr.DATABROKER, "vcan", tmp_path, "t/r")
    assert started == []
    monkeypatch.setenv("SDV_VSS_AUTH_REQUIRED", "1")
    monkeypatch.setenv("SDV_VSS_AUTH", str(made))
    stack.start(ctx, attr.DATABROKER, "vcan", tmp_path, "t/r")
    assert len(started) == 1 and "--jwt-public-key" in started[0]


@posix
@openssl
def test_a_standing_stack_with_tokens_has_a_second_can_provider_that_waits(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, made: Path) -> None:
    """The keeper starts it when the tokens were renewed. It is the first one in all but its name."""
    seen: List[List[str]] = []
    monkeypatch.setattr(stack, "docker", lambda *a, **k: seen.append(list(a)))
    monkeypatch.setattr(stack, "VCAN_READY_S", 0)
    for name in ("wait_log", "listeners_now", "refuse_listeners", "allowances", "remove_stack"):
        monkeypatch.setattr(stack, name, lambda *a, **k: None)

    def up(standing: bool) -> List[List[str]]:
        del seen[:]
        ctx = ctx_of(tmp_path, {attr.RECORDER: IMG, attr.APP: IMG}, tmp_path / "in")
        ctx.standing = standing
        stack.up_can_provider(ctx, "vcan", tmp_path, "t/up", {"listeners_feed": {"ok": True}})
        return [list(a) for a in seen]
    assert len(up(True)) == 1
    monkeypatch.setenv("SDV_VSS_AUTH", str(made))
    assert len(up(False)) == 1
    first, spare = up(True)
    name = stack.NAMES[attr.CAN_PROVIDER]
    assert first[:2] == ["run", "-d"] and spare[0] == "create"
    assert [w if w != name else name + "-next" for w in first[2:]] == spare[1:] and name + "-next" in spare


@posix
@openssl
def test_on_each_container_gets_its_own_token_and_no_other(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, made: Path) -> None:
    off = argvs(monkeypatch, tmp_path)
    monkeypatch.setenv("SDV_VSS_AUTH", str(made))
    on = argvs(monkeypatch, tmp_path)
    assert on[attr.DATABROKER][-6:] == ["--jwt-public-key", "/vss-auth/broker/jwt.pub.pem", "--tls-cert", "/vss-auth/broker/tls.pem",
                                        "--tls-private-key", "/vss-auth/broker/tls.key"]
    assert "--insecure" in off[attr.DATABROKER] and "--insecure" not in on[attr.DATABROKER]
    changed = {attr.DATABROKER: {"--insecure"}, attr.CAN_PROVIDER: {"grpc://" + stack.BROKER}}
    assert "grpcs://" + stack.BROKER in on[attr.CAN_PROVIDER]
    level = "RUST_LOG=info,databroker::grpc::server=debug"       # it logs a call without a token at this level, and at the next one the tokens
    assert level in on[attr.DATABROKER] and "trace" not in str(on) and level not in off[attr.DATABROKER]
    for comp, a in on.items():
        text = " ".join(a)
        assert str(made / "issuer") not in text and "src=%s," % made not in text
        others = [c for c in access.ACCESS if c != comp and str(made / c) + "," in text]
        assert others == []
        assert (str(made / comp) + "," in text) == (comp != attr.DATABROKER)
        assert set(off[comp]) - {"/witness.py"} - changed.get(comp, set()) <= set(a)
    for comp, program in PYTHON_CLIENTS.items():
        a = on[comp]
        k = a.index("/vss-auth/token_run.py")
        assert a[k + 1] == program and a[a.index("--entrypoint") + 1] == "python"
    w = on[stack.WITNESS]
    assert w.count("--entrypoint") == 1 and w[w.index(IMG) + 1:][:3] == ["/vss-auth/token_run.py", "/witness.py", stack.BROKER]
    assert "token = /vss-auth/own/token\nroot_ca_path = /vss-auth/own/broker.pem\n" in stack.can_provider_ini()
    assert "eyJ" not in (tmp_path / "vss-auth.json").read_text()


@posix
def test_the_stacks_programs_are_the_images_own() -> None:
    files = {attr.RECORDER: "sdv/stack/recorder", attr.APP: "sdv/apps/hard-brake-hazard", attr.BRIDGE: "sdv/bridge", stack.CONNECTOR: "sdv/connector"}
    for comp, where in files.items():
        entry = re.findall(r"^ENTRYPOINT (.+)$", (REPO / where / "Dockerfile").read_text(encoding="utf-8"), re.M)[-1]
        assert json.loads(entry) == ["python", stack.VSS_AUTH_PROGRAMS[comp]]


@posix
@openssl
def test_a_bad_deployment_stops_the_stack_at_its_first_container(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def refused(value: str, why: str) -> None:
        monkeypatch.setenv("SDV_VSS_AUTH", value)
        with pytest.raises(stack.StackError, match=why):
            argvs(monkeypatch, tmp_path)
    for value in ("", "relative", "/a b", "/a,readonly=false", "/a:rw", "/a/"):
        refused(value, "no plain absolute path")
    refused(str(tmp_path / "none"), "holds no deployment")
    vss_auth.make(tmp_path / "ros", "ros")
    refused(str(tmp_path / "ros"), "for the ros feed")
    vss_auth.make(tmp_path / "short", "vcan", 1)
    refused(str(tmp_path / "short"), "too near for a run: renew")
    vss_auth.make(tmp_path / "d", "vcan")
    (tmp_path / "d" / attr.APP / "token").unlink()
    refused(str(tmp_path / "d"), "hard-brake-hazard: the token file cannot be read")


@posix
def test_a_databroker_that_does_not_say_it_checks_tokens_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    log = ["Authorization is not enabled."]
    monkeypatch.setattr(stack, "container_logs", lambda _n: log[0])
    stack.vss_auth_confirm()
    monkeypatch.setenv("SDV_VSS_AUTH", str(tmp_path))
    with pytest.raises(stack.StackError, match="does not say it checks tokens"):
        stack.vss_auth_confirm()
    log[0] = "Using '/vss-auth/broker/jwt.pub.pem' to authenticate access tokens"
    with pytest.raises(stack.StackError, match="does not say it uses its certificate"):
        stack.vss_auth_confirm()
    log[0] += "\nUsing TLS"
    stack.vss_auth_confirm()


@posix
def test_the_copies_of_the_container_arguments_agree() -> None:
    want = vss_auth.client_args(["run", IMG], IMG, "hard-brake-hazard", Path("/dep"), program="/app/app.py")
    off = ota_lite.app_run_argv("hard-brake-hazard", IMG, IMG)
    assert ota_lite.app_run_argv("hard-brake-hazard", IMG, IMG, vss_auth="/dep") == off[:-1] + want[1:]
    want = vss_auth.client_args(["run", IMG], IMG, "overspeed-warning", Path("/dep"))       # its image runs a C++ program
    off = ota_lite.app_run_argv("overspeed-warning", IMG, IMG)
    assert ota_lite.app_run_argv("overspeed-warning", IMG, IMG, vss_auth="/dep") == off[:-1] + want[1:]
    plain = vhal_launch.tap_argv("docker", IMG, 1, 1, 55555, "/t.py", "0" * 16)
    i = plain.index("--entrypoint")
    want = vss_auth.client_args(["run", IMG], IMG, "aaos-tap", Path("/dep"), program="/vhal_tap.py")
    assert vhal_launch.tap_argv("docker", IMG, 1, 1, 55555, "/t.py", "0" * 16, "/dep") == plain[:i] + want[1:] + plain[i + 4:]
    assert vhal_launch.VSS_AUTH_NAME in access.ACCESS and ota_lite.VSS_READER in access.ACCESS


@posix
def test_ota_and_the_tap_refuse_a_deployment_without_their_tokens(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    now = time.time()
    assert ota_lite.vss_auth_problems("relative", [], now) != []
    assert len(ota_lite.vss_auth_problems(str(tmp_path), ["hard-brake-hazard"], now)) == 5
    assert vhal_launch.vss_auth_dir() is None
    monkeypatch.setenv("SDV_VSS_AUTH", str(tmp_path))
    with pytest.raises(vhal_launch.LaunchRefused, match="aaos-tap/token is missing"):
        vhal_launch.vss_auth_dir()
    for name in ("ota-lite/token", "hard-brake-hazard/token", "aaos-tap/token", "bin/token_run.py"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(fake_token(int(now) + 3600))
    assert [p for p in ota_lite.vss_auth_problems(str(tmp_path), ["hard-brake-hazard"], now) if "broker.pem is missing" not in p] == []
    with pytest.raises(vhal_launch.LaunchRefused, match="aaos-tap/broker.pem is missing"):
        vhal_launch.vss_auth_dir()
    for name in ("ota-lite", "hard-brake-hazard", "aaos-tap"):
        (tmp_path / name / "broker.pem").write_text("c")
    assert ota_lite.vss_auth_problems(str(tmp_path), ["hard-brake-hazard"], now) == []
    assert "not on loopback" in ota_lite.vss_auth_problems(str(tmp_path), [], now, "203.0.113.5:55555")[0]
    assert ota_lite.ota_health.LOOPBACK.pattern == token_run.LOOPBACK.pattern
    assert ota_lite.ota_health.BROKER_CERT == token_run.CERT_NAME == vss_auth.CERT_COPY
    for text, why in ((fake_token(int(now) + 60), "ends within"), ("a.b.c", "cannot be read")):
        (tmp_path / "hard-brake-hazard/token").write_text(text)
        problems = ota_lite.vss_auth_problems(str(tmp_path), ["hard-brake-hazard"], now)
        assert len(problems) == 1 and "hard-brake-hazard: the token" in problems[0] and why in problems[0]
    assert vhal_launch.vss_auth_dir() == str(tmp_path)


@posix
@pytest.mark.parametrize("script, comp, env", [
    ("sdv/cluster/feeder-start.sh", "cluster-feed", {"FEED_VENV": "V", "FEED_BIND": "b", "FEED_TO": "t"}),
    ("sdv/cpp/drivestate/drive-state-start.sh", "drive-state", {"DRIVE_BIN": "/bin/true"}),
    ("sdv/cpp/carstate/car-state-start.sh", "car-state", {"CARSTATE_BIN": "/bin/true", "CARSTATE_STATE_DIR": str(REPO)}),
])
def test_the_start_scripts_pass_the_token_by_file(tmp_path: Path, script: str, comp: str, env: Dict[str, str]) -> None:
    (tmp_path / "taskset").write_text("#!/bin/sh\necho \"token=${SDV_VSS_TOKEN_FILE-unset} $*\"\n")
    (tmp_path / "taskset").chmod(0o755)
    full = dict(env, PATH="%s:/usr/bin:/bin" % tmp_path, HOME=str(tmp_path), SDV_CONTAINER_CPUSET="3")

    def run(**more: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["sh", str(REPO / script)], env=dict(full, **more), stdin=subprocess.DEVNULL, capture_output=True, text=True)
    off = run()
    assert off.returncode == 0 and off.stdout.startswith("token=unset ") and "token_run" not in off.stdout
    bad = run(SDV_VSS_AUTH=str(tmp_path / "dep"))
    assert bad.returncode == 2 and bad.stdout == "" and "no token for " + comp in bad.stderr
    for name in (comp + "/token", "bin/token_run.py", comp + "/broker.pem"):
        if name.endswith("broker.pem") and script == "sdv/cluster/feeder-start.sh":          # a deployment of format 1
            bad = run(SDV_VSS_AUTH=str(tmp_path / "dep"))
            assert bad.returncode == 2 and bad.stdout == "" and "no certificate of the databroker" in bad.stderr
        (tmp_path / "dep" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "dep" / name).write_text("a.b.c")
    on = run(SDV_VSS_AUTH=str(tmp_path / "dep"))
    assert on.returncode == 0 and on.stdout.startswith("token=%s/dep/%s/token " % (tmp_path, comp))
    assert ("bin/token_run.py" in on.stdout) == (script == "sdv/cluster/feeder-start.sh")


@posix
@pytest.mark.parametrize("inherited", [{}, {"SDV_VSS_TOKEN_FILE": "/other/token"}])
def test_the_score_start_gives_the_token_to_the_feed_alone(tmp_path: Path, inherited: Dict[str, str]) -> None:
    here = tmp_path / "set"
    here.mkdir()
    shutil.copy(str(REPO / "sdv/score/score-start.sh"), str(here))
    for name in ("cl-super", "cl-gw", "cl-feed", "libcl_score.so", "orin.json"):
        (here / name).write_text("x")
    (tmp_path / "taskset").write_text("#!/bin/sh\necho \"env=${SDV_VSS_TOKEN_FILE-unset}\"\nprintf '%s\\n' \"$@\"\n")
    (tmp_path / "taskset").chmod(0o755)
    env = dict(inherited, PATH="%s:/usr/bin:/bin" % tmp_path, HOME=str(tmp_path), SDV_CONTAINER_CPUSET="3", FEED_BIND="b", FEED_TO="t")

    def run(**more: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["sh", str(here / "score-start.sh")], env=dict(env, **more), capture_output=True, text=True)
    off = run()
    assert off.returncode == 0 and off.stdout.startswith("env=unset\n") and "token" not in off.stdout
    dep = tmp_path / "dep"
    assert "no token for cluster-feed" in run(SDV_VSS_AUTH=str(dep)).stderr and "no absolute path" in run(SDV_VSS_AUTH="dep").stderr
    (dep / "cluster-feed").mkdir(parents=True)
    (dep / "cluster-feed" / "token").write_text("a.b.c")
    on = run(SDV_VSS_AUTH=str(dep)).stdout.splitlines()
    k = on.index("--token-file")
    assert on[0] == "env=unset" and on[k + 1:] == [str(dep / "cluster-feed" / "token"), ";"]
    assert k > on.index(str(here / "cl-feed")) and on[:k] + on[k + 2:] == off.stdout.splitlines()


def guest_script(tmp_path: Path, name: str) -> Path:
    """The guest's script with /data/sdv moved below tmp_path."""
    out = tmp_path / name
    out.write_text((REPO / "sdv/ota/guest" / name).read_text(encoding="utf-8").replace("/data/sdv/", "%s/" % (tmp_path / "data")))
    (tmp_path / "data").mkdir(exist_ok=True)
    return out


@posix
def test_the_guests_switch_outlives_an_install_that_names_another_databroker(tmp_path: Path) -> None:
    """guest_push.py install writes databroker.env whole: the switch is not in it, and both scripts still take it."""
    sys.path.insert(0, str(REPO / "sdv/ota/guest"))
    try:
        import guest_push
    finally:
        sys.path.remove(str(REPO / "sdv/ota/guest"))
    for tool in ("docker", "systemd-tmpfiles"):
        (tmp_path / tool).write_text("#!/bin/sh\n[ %s != docker ] || echo \"$*\"\n" % tool)
        (tmp_path / tool).chmod(0o755)
    broker, updater = guest_script(tmp_path, "databroker-run.sh"), guest_script(tmp_path, "ota-run.sh")
    updater.write_text(updater.read_text().replace("exec /usr/bin/python3", "exec sh -c 'echo \"auth=${SDV_VSS_AUTH-unset}\"'"))
    data, dep = tmp_path / "data", tmp_path / "dep"
    (data / "manifest.json").write_text("{}")
    (dep / "broker").mkdir(parents=True)
    for name in ("jwt.pub.pem", "tls.pem", "tls.key"):
        (dep / "broker" / name).write_text("k")
    (data / "vss-auth.env").write_text("SDV_VSS_AUTH=%s\n" % dep)

    class Remote:
        def ssh(self, command: str, stdin: Any = None, timeout: float = 0) -> Any:
            if stdin is not None:
                with tarfile.open(fileobj=io.BytesIO(stdin)) as tf:
                    assert "vss-auth.env" not in tf.getnames()
                    member = tf.extractfile("databroker.env")
                    assert member is not None
                    (data / "databroker.env").write_bytes(member.read())
            return guest_push.Result(0, b"", b"")
    remote: Any = Remote()
    guest_push.do_install(remote, IMG, None, lambda _line: None, key="bench")

    def run(script: Path) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(["sh", str(script)], env={"PATH": "%s:/usr/bin:/bin" % tmp_path}, capture_output=True, text=True)
    assert "--jwt-public-key" in run(broker).stdout and run(updater).stdout == "auth=%s\n" % dep
    for text in ("", "SDV_VSS_AUTH=\n", "SDV_VSS_AUTH=relative\n", "SDV_VSS_AUTH='/a b'\n"):         # there, and naming nothing: never open
        (data / "vss-auth.env").write_text(text)
        got = run(broker)
        assert got.returncode == 1 and "docker" not in got.stdout and "run " not in got.stdout and run(updater).stdout != "auth=unset\n", text
    (data / "vss-auth.env").unlink()
    assert "--jwt-public-key" not in run(broker).stdout and run(updater).stdout == "auth=unset\n"


@posix
def test_the_guests_databroker_takes_the_switch(tmp_path: Path) -> None:
    guest_script(tmp_path, "databroker-run.sh").rename(tmp_path / "run.sh")
    for tool in ("docker", "systemd-tmpfiles"):
        (tmp_path / tool).write_text("#!/bin/sh\n[ %s != docker ] || echo \"$*\"\n" % tool)
        (tmp_path / tool).chmod(0o755)

    def run(auth: str = "") -> "subprocess.CompletedProcess[str]":
        (tmp_path / "data" / "databroker.env").write_text("DATABROKER_IMAGE=img\n")
        if auth:
            (tmp_path / "data" / "vss-auth.env").write_text(auth)
        return subprocess.run(["sh", str(tmp_path / "run.sh")], env={"PATH": "%s:/usr/bin:/bin" % tmp_path}, capture_output=True, text=True)
    off = run()
    assert off.stdout.rstrip().endswith("-v %s/data/signals:" % tmp_path + "/signals:ro img --vss /signals/appstate.vss.json "
                                        "--address 127.0.0.1 --port 55555 --insecure")
    (tmp_path / "data" / "vss-auth-required").write_text("")
    bad = run()
    assert bad.returncode == 1 and bad.stdout == "" and "token checks are required" in bad.stderr
    line = "SDV_VSS_AUTH=%s\n" % (tmp_path / "dep")
    bad = run(line)
    assert bad.returncode == 1 and bad.stdout == "" and "public key is missing" in bad.stderr
    (tmp_path / "dep" / "broker").mkdir(parents=True)
    (tmp_path / "dep" / "broker" / "jwt.pub.pem").write_text("k")
    for name in ("tls.pem", "tls.key"):
        bad = run(line)
        assert bad.returncode == 1 and bad.stdout == "" and "certificate or its key is missing" in bad.stderr
        (tmp_path / "dep" / "broker" / name).write_text("k")
    on = run(line)
    assert "%s/dep/broker:/vss-auth/broker:ro img" % tmp_path in on.stdout
    assert on.stdout.rstrip().endswith("--port 55555 --jwt-public-key /vss-auth/broker/jwt.pub.pem --tls-cert /vss-auth/broker/tls.pem "
                                       "--tls-private-key /vss-auth/broker/tls.key")


# --- the pinned databroker -------------------------------------------------------------------------------------------------

broker_test = pytest.mark.skipif(os.environ.get("SDV_VSSAUTH_DOCKER") != "1", reason="opt-in: SDV_VSSAUTH_DOCKER=1")

PROBE = r'''
import json, os, sys, time
import grpc
from kuksa.val.v2 import types_pb2 as t, val_pb2 as p, val_pb2_grpc as g
from kuksa_client.grpc import Datapoint, VSSClient
def run(op, path, value=None):
    stub = g.VALStub(ch)
    sig = t.SignalID(path=path)
    val = t.Value(bool=value) if isinstance(value, bool) else t.Value(float=value or 0.0)
    if op == "get": return repr(stub.GetValue(p.GetValueRequest(signal_id=sig), timeout=5).data_point.value).strip()
    if op == "publish": stub.PublishValue(p.PublishValueRequest(signal_id=sig, data_point=t.Datapoint(value=val)), timeout=5)
    if op == "actuate": stub.Actuate(p.ActuateRequest(signal_id=sig, value=val), timeout=5)
    if op == "subscribe": next(iter(stub.Subscribe(p.SubscribeRequest(signal_paths=[path]), timeout=5)))
    if op == "ends":
        try:
            for _ in stub.Subscribe(p.SubscribeRequest(signal_paths=[path]), timeout=30): pass
        except grpc.RpcError as e: return "ended " + e.code().name
        return "ended"
    if op == "v1set":
        with VSSClient("127.0.0.1", 55555) as c: c.set_current_values({path: Datapoint(value)})
    return "OK"
out = []
cert = os.environ.get("PROBE_CERT")
ch = grpc.insecure_channel("127.0.0.1:55555") if cert is None else grpc.secure_channel(
    "127.0.0.1:55555", grpc.ssl_channel_credentials(open(cert, "rb").read()))
for step in json.loads(sys.argv[1]):
    try: out.append(run(*step))
    except grpc.RpcError as e: out.append(e.code().name)
    except Exception as e: out.append(type(e).__name__ + ": " + str(e)[:200])
print(json.dumps(out))
'''


def sh(*a: str, ok: bool = True) -> str:
    r = subprocess.run(["docker"] + list(a), capture_output=True, text=True, timeout=180)
    assert r.returncode == 0 or not ok, r.stderr[-1500:]
    return r.stdout + r.stderr


class Rig:
    """One databroker of this test's own, in a namespace with nothing but loopback, and probes beside it."""

    def __init__(self, tmp: Path, auth: Any) -> None:
        self.tmp, self.auth, self.name = tmp, auth, "sdv-vssauth-test-" + uuid.uuid4().hex[:10]
        self.image = stack.upstream_ref(IMAGES, attr.DATABROKER)
        self.client = IMAGES["local"][attr.RECORDER]["tag"]
        for ref in (self.image, self.client):
            sh("image", "inspect", "-f", "{{.Id}}", ref)
        (tmp / "probe.py").write_text(PROBE)
        self.others: List[str] = []
        args = ["run", "-d", "--pull", "never", "--name", self.name, "--network", "none", "--read-only", "-v", "%s:/in:ro" % GEN, self.image,
                "--vss", "/in/vss-databroker.json", "--address", "127.0.0.1", "--port", "55555", "--insecure"]
        sh(*(args if auth is None else vss_auth.broker_args(args, self.image, auth)))
        self.wait(lambda: "Listening on" in self.logs(self.name), "the databroker")

    def wait(self, pred: Any, what: str, timeout: float = 120) -> None:
        end = time.monotonic() + timeout
        while not pred():
            assert time.monotonic() < end, "timed out waiting for %s\n%s" % (what, "".join(self.logs(n)[-1500:] for n in [self.name] + self.others))
            time.sleep(0.3)

    def logs(self, name: str) -> str:
        return sh("logs", name)

    def probe(self, who: Any, *steps: Any, auth: Any = None) -> List[str]:
        args = ["run", "--rm", "--pull", "never", "--network", "container:" + self.name, "-v", "%s:/probe.py:ro" % (self.tmp / "probe.py")]
        bare = [] if self.auth is None else ["-v", "%s:/c.pem:ro" % (self.auth / "broker" / "tls.pem"), "-e", "PROBE_CERT=/c.pem"]
        args = (args + bare + ["--entrypoint", "python", self.client, "/probe.py", json.dumps(steps)] if who is None else
                vss_auth.client_args(args + [self.client, json.dumps(steps)], self.client, who, auth or self.auth, program="/probe.py"))
        return list(json.loads([ln for ln in sh(*args).splitlines() if ln.startswith("[\"")][-1]))          # gRPC has lines of its own

    def close(self) -> None:
        for n in self.others + [self.name]:
            sh("rm", "-f", n, ok=False)


@pytest.fixture()
def rig(tmp_path: Path) -> Iterator[Rig]:
    vss_auth.make(tmp_path / "dep", "vcan")
    r = Rig(tmp_path, tmp_path / "dep")
    yield r
    r.close()


@broker_test
def test_the_databroker_refuses_what_the_table_does_not_give(rig: Rig) -> None:
    assert "to authenticate access tokens" in rig.logs(rig.name)
    no, bare = "PERMISSION_DENIED", "UNAUTHENTICATED"
    assert rig.probe(None, ["get", access.SPEED], ["publish", access.SPEED, 1.0], ["subscribe", access.SPEED]) == [bare] * 3
    assert rig.probe(attr.CAN_PROVIDER, ["publish", access.SPEED, 7.0], ["publish", access.HAZARD, True], ["actuate", access.HAZARD, True],
                     ["publish", access.HAZARD_APP + ".State", 0.0]) == ["OK", no, no, no]
    got = rig.probe(attr.APP, ["get", access.V], ["publish", access.V, 0.0], ["publish", access.SPEED, 0.0], ["publish", access.HAZARD, True],
                    ["publish", access.VSS_CLAIM + ".Verdict", 0.0], ["publish", access.CONTROL + ".Velocity", 0.0], ["actuate", access.HAZARD, True])
    assert got[1:6] == [no] * 5 and got[6] == "UNAVAILABLE" and got[0] != no        # allowed, and no provider serves the light yet
    assert rig.probe("twin-connector", ["get", access.SPEED], ["publish", access.SPEED, 0.0], ["actuate", access.HAZARD, True],
                     ["v1set", access.SPEED, 9.0])[1:3] == [no, no]
    assert "7" in rig.probe("twin-connector", ["get", access.SPEED])[0]             # the v1 write above changed nothing
    assert rig.probe("aaos-tap", ["get", access.A_X]) == [no]


@broker_test
def test_a_forged_and_an_ended_token_are_refused_and_a_renewed_one_works(rig: Rig, tmp_path: Path) -> None:
    vss_auth.make(tmp_path / "other", "vcan")
    shutil.copy(str(rig.auth / "broker" / "tls.pem"), str(tmp_path / "other" / attr.CAN_PROVIDER / "broker.pem"))
    assert rig.probe(attr.CAN_PROVIDER, ["publish", access.SPEED, 1.0], auth=tmp_path / "other") == ["UNAUTHENTICATED"]
    now = int(time.time())
    token = rig.auth / attr.CAN_PROVIDER / "token"
    token.write_text(vss_auth.sign_token(attr.CAN_PROVIDER, rig.auth / "issuer" / "key.pem", now, now + 12))
    got = rig.probe(attr.CAN_PROVIDER, ["publish", access.SPEED, 1.0], ["ends", access.SPEED], ["publish", access.SPEED, 2.0])
    assert got[0] == "OK" and got[1].startswith("ended") and got[1] != "ended DEADLINE_EXCEEDED" and got[2] == "UNAUTHENTICATED"
    vss_auth.renew(rig.auth)
    assert rig.probe(attr.CAN_PROVIDER, ["publish", access.SPEED, 1.0]) == ["OK"]


OTA_READS = r"""
import sys, time
sys.path.insert(0, "/repo/sdv/ota")
import ota_kuksa
src = ota_kuksa.KuksaSource("127.0.0.1:55555")
end = time.monotonic() + 6
while True:
    try:
        print("read", src.read([sys.argv[1]])); break
    except Exception as exc:
        if time.monotonic() > end:
            print("failed", type(exc).__name__, str(exc).replace("\n", " ")[:300]); break
        time.sleep(0.3)
"""


def ota_reads(rig: Rig, auth: Path, path: str) -> str:
    """The updater's own reader (ota_kuksa), as the host's program runs it: its token by the variable, no launcher."""
    said = sh("run", "--rm", "--pull", "never", "--network", "container:" + rig.name, "-v", "%s:/repo/sdv/ota:ro" % (REPO / "sdv" / "ota"),
              "-v", "%s:/own:ro" % (auth / "ota-lite"), "-e", "SDV_VSS_TOKEN_FILE=/own/token", "-e", "PYTHONDONTWRITEBYTECODE=1",
              "--entrypoint", "python", rig.client, "-c", OTA_READS, path)
    return [ln for ln in said.splitlines() if ln.startswith(("read ", "failed "))][-1]


@broker_test
@pytest.mark.parametrize("false", ["one that asks for nothing", "one with a certificate of its own"])
def test_a_false_databroker_on_the_port_gets_no_call_and_gives_no_value(tmp_path: Path, false: str) -> None:
    """The databroker on the port is another than the deployment's: it takes every call, or holds another
    deployment's certificate. Each kind of client (Python under the launcher, kuksa-client, the updater's reader, the CAN
    provider and the C++ library) opens no call on it."""
    mine, other = tmp_path / "dep", tmp_path / "other"
    vss_auth.make(mine, "vcan")
    vss_auth.make(other, "vcan")
    r = Rig(tmp_path, None if false == "one that asks for nothing" else other)
    try:
        got = r.probe(attr.CAN_PROVIDER, ["publish", access.SPEED, 1.0], ["subscribe", access.SPEED], ["v1set", access.SPEED, 1.0], auth=mine)
        assert got[:2] == ["UNAVAILABLE"] * 2 or got[:2] == ["DEADLINE_EXCEEDED"] * 2, got
        assert got[2] != "OK", got
        assert ota_reads(r, mine, access.SPEED).startswith("failed VSSClientError")
        in_dir = tmp_path / "in"
        in_dir.mkdir()
        for src in (GEN / "vss-can-mapping.json", stack.SLICE_DBC, RECORDING):
            shutil.copy(str(src), str(in_dir / src.name))
        os.environ["SDV_VSS_AUTH"] = str(mine)          # the fixture _off takes it away again
        try:
            (in_dir / "can-provider.ini").write_text(stack.can_provider_ini())
        finally:
            del os.environ["SDV_VSS_AUTH"]
        image = stack.upstream_ref(IMAGES, attr.CAN_PROVIDER)
        words = ["run", "-d", "--pull", "never", "--name", r.name + "-can", "--network", "container:" + r.name, "--read-only", "--tmpfs",
                 "/tmp:rw,exec,size=256m", "-v", "%s:/in:ro" % in_dir, image, "grpcs://" + stack.BROKER, "--config", "/in/can-provider.ini",
                 "--dbcfile", "/in/slice.dbc", "--mapping", "/in/vss-can-mapping.json", "--dbc2val", "--no-val2dbc", "--no-infinite",
                 "--dumpfile", "/in/sigsim.log", "--canport", "vcan0"]
        r.others.append(r.name + "-can")
        sh(*vss_auth.client_args(words, image, attr.CAN_PROVIDER, mine))
        time.sleep(12)
        assert "Update datapoint requests sent" not in r.logs(r.name + "-can")
        reader = attr.CAN_PROVIDER if r.auth else None
        assert "float" not in r.probe(reader, ["get", access.SPEED], auth=r.auth)[0]          # nobody wrote it
        car = cpp_car_state()
        state = tmp_path / "state"
        state.mkdir(mode=0o700)
        base = ["run", "--pull", "never", "--network", "container:" + r.name, "-v", "%s:/car:ro" % car, "-v", "%s:/state" % state,
                "--entrypoint", "/car", "--user", "%d:%d" % (os.getuid(), os.getgid())]
        cpp = IMAGES["cppbuild"]["amd64"]["id"]
        sh(*(base[:1] + ["--rm"] + base[1:] + [cpp, "init", "--state-dir", "/state"]))
        r.others.append(r.name + "-car")
        sh(*vss_auth.client_args(base[:1] + ["-d", "--name", r.name + "-car"] + base[1:] + [
            cpp, "run", "--state-dir", "/state", "--databroker", "127.0.0.1:55555", "--simulate", "range,temp"], cpp, "car-state", mine))
        time.sleep(5)
        log = r.logs(r.name + "-car")
        assert ("UNAVAILABLE" in log or "DEADLINE_EXCEEDED" in log) and "UNAUTHENTICATED" not in log, log[-1500:]
        assert "float" not in r.probe(reader and "car-state", ["get", access.RANGE], auth=r.auth)[0]
    finally:
        r.close()


@broker_test
def test_the_updaters_reader_takes_its_value_from_the_deployments_databroker(rig: Rig) -> None:
    assert rig.probe("drive-state", ["publish", access.DRIVE + ".MrmState", 0.0]) != ["UNAVAILABLE"]          # the databroker is there
    assert ota_reads(rig, rig.auth, access.SPEED).startswith("read {")


@broker_test
def test_a_streams_end_at_its_tokens_end_is_no_refusal_to_a_cpp_client(rig: Rig) -> None:
    """The status is OK, so no line of a program says UNAUTHENTICATED, which sdv-fault-watch would write as a security event. One opened
    with the ended token ends in the same way, with no value."""
    vss_auth.renew(rig.auth, 15 / 3600)
    call = json.dumps({"id": 1, "op": "kuksa-subscribe", "target": "127.0.0.1:55555", "paths": [access.SPEED], "count": 1000, "timeout_s": 60})
    image = IMAGES["cppbuild"]["amd64"]["id"]
    words = ["run", "--rm", "--pull", "never", "--network", "container:" + rig.name, "-v", "%s:/v:ro" % cpp_build("sdvcpp_vectors"), "--entrypoint",
             "/bin/sh", image, "-c", "echo '%s' | /v" % call]
    first, late = (json.loads(sh(*vss_auth.client_args(words, image, stack.WITNESS, rig.auth)).splitlines()[0]) for _ in range(2))
    assert first["ok"] is True and [e[0] for u in first["updates"] for e in u] == [access.SPEED], first
    assert late["ok"] is True and not any(late["updates"]), late


def cpp_car_state() -> Path:
    return cpp_build("sdv-car-state")


def cpp_build(target: str) -> Path:
    """The target's build of this tree (sdv/cpp/build_image.py build --extract)."""
    out = subprocess.run([sys.executable, "-B", str(REPO / "sdv/cpp/build_image.py"), "sources", "--target", target],
                         capture_output=True, text=True, cwd=str(REPO), check=True).stdout
    digest = re.findall(r"[0-9a-f]{64}", out)[0]
    binary = Path("~/.cache/sdvcpp/amd64").expanduser() / target / digest / target
    assert binary.is_file(), "build this tree's %s first" % target
    return binary


@broker_test
def test_without_the_switch_anyone_writes_anything(tmp_path: Path) -> None:
    r = Rig(tmp_path, None)
    try:
        assert "Authorization is not enabled" in r.logs(r.name)
        assert r.probe(None, ["publish", access.SPEED, 1.0], ["publish", access.HAZARD, True]) == ["OK", "OK"]
    finally:
        r.close()


@broker_test
def test_the_stacks_own_containers_run_with_their_tokens(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """stack.start()'s argument vectors, run as they are but for the names and the network: the upstream mock provider, the CAN
    provider replaying the recording, the recorder, the witness and the hazard app, whose light must come on."""
    assert RECORDING.is_file(), "needs the recording"
    in_dir, out = tmp_path / "in", tmp_path / "out"
    in_dir.mkdir()
    out.mkdir()
    monkeypatch.setenv("SDV_VSS_AUTH", str(rig.auth))
    for src in (GEN / "vss-databroker.json", GEN / "vss-can-mapping.json", stack.SLICE_DBC, RECORDING):
        shutil.copy(str(src), str(in_dir / src.name))
    (in_dir / "can-provider.ini").write_text(stack.can_provider_ini())

    def docker(*a: str, **_k: Any) -> None:
        args = list(a)
        name = rig.name + args[args.index("--name") + 1]
        args[args.index("--name") + 1] = name
        args[args.index("--network") + 1] = "container:" + rig.name
        k = args.index("--label")               # a stack run beside this one removes every container with the stack's label
        del args[k:k + 2]
        rig.others.append(name)
        sh(*(args[:1] + ["--pull", "never"] + args[1:]))
    monkeypatch.setattr(stack, "docker", docker)
    ids = {c: IMAGES["local"][c]["tag"] for c in (attr.RECORDER, attr.APP)}
    ctx = ctx_of(tmp_path, ids, in_dir)
    for comp in (attr.MOCK_PROVIDER, attr.RECORDER, stack.WITNESS, attr.APP, attr.CAN_PROVIDER):
        stack.start(ctx, comp, "dumpfile", out, "t/r")

    def light() -> bool:            # as the recorder, a reader with its own token, saw it: on for a moment only
        csv = out / "vss-recorder.csv"
        return csv.exists() and re.search(re.escape(access.HAZARD) + r"[^\n]*,(?i:true)\b", csv.read_text()) is not None
    rig.wait(light, "the hazard light", 240)
    assert access.SPEED in (out / stack.WITNESS_LOG).read_text()
    assert (out / "hard-brake-hazard.jsonl").stat().st_size > 0
    assert not any("eyJ" in rig.logs(n) for n in [rig.name] + rig.others)


BRAKING = r'''
import time
from kuksa_client.grpc import Datapoint, VSSClient
with VSSClient("127.0.0.1", 55555) as c:
    while True:
        c.set_current_values({"%s": Datapoint(20.0), "%s": Datapoint(-6.0)})
        time.sleep(0.02)
''' % (access.V, access.A_X)
WATCHED = r'''
import time
from kuksa_client.grpc import VSSClient
with VSSClient("127.0.0.1", 55555) as c:
    for got in c.subscribe_current_values(["%s"]):
        for p in got.values():
            if p is not None: print("light", time.time(), p.value, flush=True)
''' % access.HAZARD


@broker_test
def test_the_light_goes_off_when_the_application_that_asked_for_it_is_killed(rig: Rig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the images of the stack and their tokens: the car brakes hard all the time. Killed and started again at
    once, the light stays on; killed for good, it is off within 5 s, also when its provider starts again after that; and
    the next application that sees the braking has it on again."""
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("SDV_VSS_AUTH", str(rig.auth))
    names: Dict[str, str] = {}

    def docker(*a: str, **_k: Any) -> None:
        args = list(a)
        k = args.index("--name")
        names[args[k + 1]] = args[k + 1] = rig.name + args[k + 1]
        args[args.index("--network") + 1] = "container:" + rig.name
        k = args.index("--label")
        del args[k:k + 2]
        rig.others.append(args[args.index("--name") + 1])
        sh(*(args[:1] + ["--pull", "never"] + args[1:]))
    monkeypatch.setattr(stack, "docker", docker)

    def run(name: str, who: str, program: str) -> str:
        (tmp_path / (name + ".py")).write_text(program)
        name_ = rig.name + "-" + name
        args = ["run", "-d", "--pull", "never", "--name", name_, "--network", "container:" + rig.name,
                "-v", "%s:/%s.py:ro" % (tmp_path / (name + ".py"), name), rig.client]
        rig.others.append(name_)
        sh(*vss_auth.client_args(args, rig.client, who, rig.auth, program="/%s.py" % name))
        return name_
    ids = {c: IMAGES["local"][c]["tag"] for c in (attr.RECORDER, attr.APP)}
    ctx = ctx_of(tmp_path, ids, tmp_path)
    watch = run("watch", attr.RECORDER, WATCHED)

    def lights() -> List[Tuple[float, bool]]:
        """The changes of the light, by the reader's clock."""
        seen: List[Tuple[float, bool]] = []
        for ln in rig.logs(watch).splitlines():
            if ln.startswith("light "):
                at, on = float(ln.split()[1]), ln.split()[2] == "True"
                if not seen or seen[-1][1] != on:
                    seen.append((at, on))
        return seen
    stack.start(ctx, attr.MOCK_PROVIDER, "dumpfile", out, "t/r")
    rig.wait(lambda: lights(), "the lamp's provider")
    stack.start(ctx, attr.APP, "dumpfile", out, "t/r")
    run("brake", attr.CAN_PROVIDER, BRAKING)
    rig.wait(lambda: lights()[-1][1], "the light")
    app, lamp = names[stack.NAMES[attr.APP]], names[stack.NAMES[attr.MOCK_PROVIDER]]
    time.sleep(3)
    sh("kill", app)
    sh("start", app)
    time.sleep(8)
    assert [on for _t, on in lights()] == [False, True], "the light went out while its application was started again"
    killed = time.time()
    sh("kill", app)
    rig.wait(lambda: not lights()[-1][1], "the end of the request", 15)
    assert lights()[-1][0] - killed < 5.0, rig.logs(lamp)[-2000:]
    sh("restart", "-t", "1", lamp)
    time.sleep(4)
    assert not lights()[-1][1], "the provider that started again took the ended request for one"
    sh("start", app)
    rig.wait(lambda: lights()[-1][1], "the light, asked for by the next application")
    assert [on for _t, on in lights()] == [False, True, False, True]


@broker_test
def test_a_cpp_client_writes_with_its_token_and_not_without(rig: Rig, tmp_path: Path) -> None:
    """sdv-car-state's build of this tree, run beside the databroker."""
    binary = cpp_car_state()
    base = ["run", "--pull", "never", "--network", "container:" + rig.name, "-v", "%s:/car:ro" % binary, "--entrypoint", "/car",
            "--user", "%d:%d" % (os.getuid(), os.getgid())]
    image = IMAGES["cppbuild"]["amd64"]["id"]
    tail = [image, "run", "--state-dir", "/state", "--databroker", "127.0.0.1:55555", "--simulate", "range,temp"]

    def start(suffix: str, args: List[str]) -> str:
        state = tmp_path / ("state" + suffix)
        state.mkdir(mode=0o700)
        mount = ["-v", "%s:/state" % state]
        sh(*(base[:1] + ["--rm"] + mount + base[1:] + [image, "init", "--state-dir", "/state"]))
        rig.others.append(rig.name + suffix)
        sh(*(args[:1] + ["-d", "--name", rig.name + suffix] + mount + args[1:]))
        return rig.name + suffix
    bad = start("-bad", base + ["-e", "SDV_VSS_TOKEN_FILE=/none"] + tail)
    rig.wait(lambda: sh("inspect", "-f", "{{.State.Status}} {{.State.ExitCode}}", bad).split() == ["exited", "1"], "the refusal")
    assert "SDV_VSS_TOKEN_FILE names no file" in rig.logs(bad)
    none = start("-none", base + tail)
    time.sleep(5)
    assert sh("inspect", "-f", "{{.State.Running}}", none).strip() == "true"
    # without the variable it speaks no TLS, so the databroker hears no call of it
    assert re.search("UNAUTHENTICATED|UNAVAILABLE|DEADLINE_EXCEEDED", rig.logs(none)) and rig.probe("cluster-feed", ["get", access.RANGE])[0] == ""
    good = start("-good", vss_auth.client_args(base + tail, image, "car-state", rig.auth))
    rig.wait(lambda: re.match(r"[a-z]+[0-9]*: [0-9]", rig.probe("cluster-feed", ["get", access.RANGE])[0]), "the range")
    assert "eyJ" not in rig.logs(good)
