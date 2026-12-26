"""test_sdv_ota_release.py -- the release statement and its PC signer (sdv/ota).

What it holds:
  * the statement's format: release.schema.json, the canonical encoding (sorted keys, compact, ASCII, no float, no
    trailing newline) held to a fixture written by hand, the strict parse (UTF-8, one object, no duplicate key, a size
    bound), every required field, `test` only as true and then with no `cloud_gate`, a release with no companions,
    `sequence` an integer in range, `not_after` a real UTC time;
  * the cloud-gate record's format and the gate: the signer refuses unless the record says PASS for exactly the
    statement's image_id, record name and run id, and these refusals come before any openssl call, so the tests that
    hold them run where openssl lacks Ed25519 too;
  * the signer's other refusals, also before openssl: a `now` with no time zone, a not_after already past, a sequence
    that is not the ledger's highest + 1 (1 on an empty ledger; S1-S3), a ledger holding a sequence twice (S6), a
    ledger another signing holds locked (S5), a ledger entry with no key or kind or of the other kind, a key inside the
    repo or a git work tree, readable by others (POSIX), a link or not a file, a production key under a temp directory, an
    output inside the repo or over a file or missing, a `test` flag that does not match the statement, a test
    statement with no release public key; an openssl that cannot run or a temp directory that cannot be made, refused;
  * with openssl (skipped with a named reason when it lacks Ed25519 or is older than 3.0): the release key refused for
    a test statement and another key refused for a release, a ledger of another key refused, an output write that
    fails after the ledger named as a spent sequence;
  * with openssl (skipped as above): test keys made in pytest's tmp dir only, a
    signature that verifies, the ledger appended, every verify refusal (a byte changed, another key, a wrong pin, a
    test statement where none is allowed, an expired statement, signed bytes that are not canonical), a key of another
    algorithm refused, and the CLI's three commands.

On Windows the symlink and POSIX-mode tests skip with their reasons, and the rest run with Git's openssl.

Every digest, name and date here is a documentation value. Does not demonstrate: ota-lite's verification on the Orin,
the key on the signing PC, a cloud gate that ran, or any secure OTA property beyond a signature check.
"""
from __future__ import annotations

import datetime
import hashlib
import importlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
OTA_DIR = REPO / "sdv" / "ota"
FIX = HERE / "fixtures" / "ota" / "release"
UTC = datetime.timezone.utc
NOW = datetime.datetime(2099, 1, 2, 12, 0, 0, tzinfo=UTC)
ID1 = "sha256:" + "1" * 64
ID8 = "sha256:" + "8" * 64
ID9 = "sha256:" + "9" * 64
PIN0 = "sha256:" + "a" * 64          # a key's pin in a ledger line written by hand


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
def rel() -> Any:
    return _import("release")


@pytest.fixture(scope="module")
def signer() -> Any:
    return _import("sign_release")


def _st(name: str = "statement.json") -> Dict[str, Any]:
    return json.loads((FIX / name).read_text(encoding="utf-8"))


def _gate() -> Dict[str, Any]:
    return json.loads((FIX / "gate-pass.json").read_text(encoding="utf-8"))


def _dump(path: Path, value: Any) -> Path:
    path.write_text(json.dumps(value, indent=2), encoding="utf-8")
    return path


def _line(seq: Any, test: Any = False, key: Any = PIN0) -> str:
    """One ledger line as the signer writes it, with only the keys read_ledger checks."""
    return json.dumps({"sequence": seq, "test": test, "key": key}) + "\n"


def _below(s: Any, pin: Any = PIN0, test: bool = False, upto: int = 6) -> str:
    """The ledger of Setup `s` holding sequences 1 to `upto` of `pin`'s kind: the fixture statement's 7 is then the
    ledger's highest + 1. The body written, for a check that nothing was appended."""
    body = "".join(_line(n, test, pin) for n in range(1, upto + 1))
    s.ledger.write_text(body, encoding="utf-8")
    return body


def _has_ed25519() -> str:
    """Why openssl cannot sign with Ed25519 and -rawin here, or '' when it can (read without the module under test)."""
    exe = shutil.which("openssl")
    if exe is None:
        return "openssl is not on PATH"
    ver = subprocess.run([exe, "version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60).stdout
    m = re.match(rb"OpenSSL (\d+)\.", ver)
    if m is None or int(m.group(1)) < 3:
        return "this openssl is not OpenSSL 3.0 or later (Ed25519 with -rawin needs OpenSSL >= 3.0)"
    out = subprocess.run([exe, "list", "-public-key-algorithms"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if out.returncode != 0 or b"ED25519" not in out.stdout.upper():
        return "this openssl lacks Ed25519 (needs OpenSSL >= 3.0)"
    return ""


ED25519_MISSING = _has_ed25519()
needs_openssl = pytest.mark.skipif(bool(ED25519_MISSING), reason="openssl Ed25519: " + (ED25519_MISSING or "present"))


def _openssl(*args: str) -> bytes:
    done = subprocess.run(["openssl"] + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return done.stdout


def _keypair(d: Path, name: str = "k", algorithm: str = "ed25519") -> Path:
    """A test key, made only in pytest's tmp dir: the private key (0600) and its public key beside it."""
    d.mkdir(parents=True, exist_ok=True)
    key = d / (name + ".pem")
    if algorithm == "ed25519":
        _openssl("genpkey", "-algorithm", "ed25519", "-out", str(key))
    else:
        _openssl("genpkey", "-algorithm", "EC", "-pkeyopt", "ec_paramgen_curve:P-256", "-out", str(key))
    os.chmod(str(key), 0o600)
    _openssl("pkey", "-in", str(key), "-pubout", "-out", str(d / (name + ".pub.pem")))
    return key


class Setup:
    """A signer's inputs in tmp: the statement, the gate record, a key path, a ledger path and an output directory."""

    def __init__(self, tmp: Path, statement: Dict[str, Any], gate: Any = None) -> None:
        self.tmp = tmp
        self.statement = _dump(tmp / "in-statement.json", statement)
        self.gate = _dump(tmp / "gate.json", _gate() if gate is None else gate)
        self.key = tmp / "keys" / "k.pem"
        self.pub = tmp / "keys" / "k.pub.pem"
        self.ledger = tmp / "ledger.jsonl"
        self.out = tmp / "out"
        self.out.mkdir()

    def kw(self, **over: Any) -> Dict[str, Any]:
        kw: Dict[str, Any] = dict(statement_path=self.statement, gate_path=self.gate, key_path=self.key,
                                  ledger_path=self.ledger, out_dir=self.out, now=NOW, test=False)
        kw.update(over)
        return kw

    def written(self) -> List[str]:
        return sorted(p.name for p in self.out.iterdir())


@pytest.fixture()
def no_openssl(rel: Any, monkeypatch: Any) -> List[List[str]]:
    """openssl is never reached: every call through the module's runner fails the test."""
    calls: List[List[str]] = []

    def run(argv: List[str], data: Any = None) -> Any:
        calls.append(list(argv))
        raise AssertionError("openssl was called: %r" % (argv,))

    monkeypatch.setattr(rel, "_run", run)
    return calls


@pytest.fixture()
def no_temp(rel: Any, monkeypatch: Any) -> None:
    """pytest's tmp dir lies under the system temp directory; production-key tests take that rule out of the way."""
    monkeypatch.setattr(rel, "temp_roots", lambda: [])


# --- the interfaces ------------------------------------------------------------------------------------------------

def test_the_module_level_names_are_the_formats(rel, signer):
    assert rel.STATEMENT_ID == "sdv-ota-release/1"
    assert rel.GATE_ID == "sdv-ota-gate/1"
    assert rel.MAX_BYTES == 4096
    assert rel.SIG_BYTES == 64
    assert rel.SEQUENCE_MAX == 2 ** 53 - 1
    assert rel.PASS == "PASS"
    assert rel.SCHEMA_FILE == OTA_DIR / "release.schema.json"
    assert signer.STATEMENT_FILE == "statement.json"
    assert signer.SIGNATURE_FILE == "statement.sig"
    for name in ("canonical", "parse", "statement_problems", "gate_record_problems", "load_gate", "gate_problems",
                 "expired", "aware", "in_work_tree", "key_problems", "openssl_problem", "public_key_der", "key_pin", "sign_bytes",
                 "verify_signature", "verify", "ReleaseRefused"):
        assert callable(getattr(rel, name)), name
    for name in ("read_ledger", "sign", "main"):
        assert callable(getattr(signer, name)), name


def test_the_schema_holds_every_field_of_section_2_2(rel):
    schema = json.loads(rel.SCHEMA_FILE.read_text(encoding="utf-8"))
    assert set(schema["required"]) == {"statement", "app", "version", "image_id", "manifest_digest", "arch", "host_role",
                                       "compat", "allowed_scenarios", "sequence", "companions", "not_after"}
    assert set(schema["properties"]) == set(schema["required"]) | {"test", "cloud_gate", "companion_gates", "information", "rxswin"}
    assert set(schema["properties"]["compat"]["required"]) == {"vss_generation_digest", "ota_lite_min"}
    assert schema["allOf"][0]["then"]["properties"]["compat"]["required"] == ["l4t"]
    gate = schema["$defs"]["gate_record"]
    assert set(gate["required"]) == {"gate", "record", "run_id", "image_id", "verdict"}
    assert schema["additionalProperties"] is False and gate["additionalProperties"] is False


# --- the canonical encoding (no openssl) ---------------------------------------------------------------------------

def test_canonical_is_the_hand_written_fixture_byte_for_byte(rel):
    expected = (FIX / "statement.canonical.json").read_bytes()
    assert rel.canonical(_st()) == expected
    assert not expected.endswith(b"\n")


def test_canonical_does_not_depend_on_the_input_order(rel):
    st = _st()
    reordered = dict(reversed(list(st.items())))
    reordered["compat"] = dict(reversed(list(st["compat"].items())))
    assert rel.canonical(reordered) == rel.canonical(st)


def test_canonical_is_ascii_and_escapes_the_rest(rel):
    assert rel.canonical({"b": "é", "a": 1}) == b'{"a":1,"b":"\\u00e9"}'


@pytest.mark.parametrize("value", [{"a": 1.0}, {"a": [0.5]}, {"a": float("nan")}])
def test_canonical_refuses_a_float(rel, value):
    with pytest.raises(rel.ReleaseRefused):
        rel.canonical(value)


def test_parse_reads_the_canonical_bytes_back(rel):
    data = (FIX / "statement.canonical.json").read_bytes()
    assert rel.parse(data, "statement") == _st()


@pytest.mark.parametrize("data, rule", [
    (b'{"a":1,"a":2}', "duplicate key"),
    (b'\xff{"a":1}', "not UTF-8"),
    (b'[1]', "not one JSON object"),
    (b'{"a":', "not JSON"),
    (b"[" * 4096, "not JSON"),                          # as deep as the size bound lets it be
    (b'{"a":"' + b"x" * 4096 + b'"}', "over 4096 bytes"),
    (b" " * 4095 + b"{}", "over 4096 bytes"),           # MAX_BYTES + 1 exactly
    (b" " * 4096 + b"{}", "over 4096 bytes"),
])
def test_parse_refuses(rel, data, rule):
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.parse(data, "statement")
    assert rule in str(exc.value)


def test_a_text_nested_deeper_than_the_reader_goes_is_refused_by_every_reader(rel, tmp_path):
    ota_manifest, ota_docker = _import("ota_manifest"), _import("ota_docker")
    deep = b"[" * 200000
    with pytest.raises(ota_manifest.ManifestRefused) as exc:
        ota_manifest.parse(deep)
    assert "not JSON" in str(exc.value)
    digest = "sha256:" + hashlib.sha256(deep).hexdigest()
    with pytest.raises(ota_docker.ProofError):
        ota_docker.proof(lambda _digest: deep, digest, "sha256:" + "a" * 64)
    member = tarfile.TarInfo("index.json")
    member.size = len(deep)
    with tarfile.open(str(tmp_path / "saved.tar"), "w") as tf:
        tf.addfile(member, io.BytesIO(deep))
    with pytest.raises(ota_docker.ProofError):
        ota_docker.tar_manifest_digest(tmp_path / "saved.tar")


# --- the statement's schema (no openssl) ---------------------------------------------------------------------------

def test_the_fixtures_pass(rel):
    assert rel.statement_problems(_st()) == []
    assert rel.statement_problems(_st("statement-test.json")) == []
    assert rel.gate_record_problems(_gate()) == []


@pytest.mark.parametrize("field", ["statement", "app", "version", "image_id", "manifest_digest", "arch", "host_role",
                                   "compat", "allowed_scenarios", "sequence", "cloud_gate", "companions", "not_after"])
def test_a_production_statement_without_a_field_is_refused(rel, field):
    st = _st()
    del st[field]
    assert rel.statement_problems(st) != []


@pytest.mark.parametrize("field, value", [
    ("statement", "sdv-ota-release/2"),
    ("app", "Hard_Brake"),
    ("version", "2.0"),
    ("image_id", "sha256:" + "1" * 63),
    ("manifest_digest", "sha256:" + "A" * 64),
    ("arch", "amd64"),
    ("host_role", "pc"),
    ("allowed_scenarios", []),
    ("allowed_scenarios", ["20990101-sigsim-42", "20990101-sigsim-42"]),
    ("sequence", 0),
    ("sequence", True),
    ("sequence", 7.0),
    ("sequence", 2 ** 53),
    ("not_after", "2099-01-31"),
    ("not_after", "2099-02-30T00:00:00Z"),
    ("not_after", "2099-01-31T00:00:00+01:00"),
    ("test", False),
    ("extra", 1),
    ("allowed_scenarios", ["Bad_Name"]),
    ("version", "01.0.0"),
    ("app", "a" * 33),
    ("not_after", "2099-01-31T24:00:00Z"),
    ("not_after", "2099-1-31T00:00:00Z"),               # strptime takes it; the schema's pattern does not
])
def test_a_statement_with_a_bad_value_is_refused(rel, field, value):
    st = _st()
    st[field] = value
    assert rel.statement_problems(st) != []


def test_a_test_false_statement_with_no_gate_is_refused(rel):
    st = _st("statement-test.json")        # a test statement names no gate; `test: false` is not a release either
    st["test"] = False
    assert "cloud_gate" not in st and rel.statement_problems(st) != []


@pytest.mark.parametrize("field, value", [
    ("l4t", "39.2.1"), ("vss_generation_digest", "sha256:7"), ("ota_lite_min", "1.0"), ("extra", "x")])
def test_a_bad_compat_is_refused(rel, field, value):
    st = _st()
    st["compat"][field] = value
    assert rel.statement_problems(st) != []


@pytest.mark.parametrize("value", [[ID8, ID8], ["sha256:%064x" % i for i in range(9)], ["sha256:8"]])
def test_a_test_statement_with_bad_companions_is_refused(rel, value):
    st = _st("statement-test.json")
    st["companions"] = value
    assert rel.statement_problems(st) != []


def _payload_release(**over):
    """A release that carries the Pi 5's payload ID8, with the gate of its own that the format asks."""
    st = _st()
    st.update(companions=[ID8], companion_gates=[{"companion": ID8, "record": "20991231-payload", "run_id": "run-7"}])
    st["compat"] = dict(st["compat"], ota_lite_min="1.3.0")
    st.update(over)
    return st


def _payload_gate(**over):
    return dict({"gate": "sdv-ota-payload-gate/1", "record": "20991231-payload", "run_id": "run-7", "payload": ID8, "verdict": "PASS"}, **over)


def test_a_release_carries_a_companion_only_with_a_gate_for_it(rel):
    """One gate for each companion, none beside, read by the first ota-lite that knows the field."""
    g = _payload_release()["companion_gates"][0]
    other = "sha256:" + "9" * 64
    assert rel.statement_problems(_payload_release()) == []
    assert rel.statement_problems(_payload_release(companions=[ID8, other], companion_gates=[dict(g, companion=other), g])) == []
    for over in ({"companion_gates": []}, {"companions": []}, {"companions": [ID8, other]}, {"companion_gates": [dict(g, companion=other)]},
                 {"companion_gates": [g, dict(g, run_id="run-8")]}, {"companion_gates": [g, g]}, {"companion_gates": [dict(g, extra=1)]},
                 {"companion_gates": [{"companion": ID8, "record": "r"}]}, {"companion_gates": g},
                 {"compat": dict(_st()["compat"], ota_lite_min="1.2.9")}):
        assert rel.statement_problems(_payload_release(**over)) != [], over
    st = _payload_release()
    del st["companion_gates"]
    assert rel.statement_problems(st) != []
    test = _st("statement-test.json")
    assert test["companions"] == [ID8] and rel.statement_problems(test) == []
    test["compat"]["ota_lite_min"] = "1.3.0"
    assert rel.statement_problems(dict(test, companion_gates=[g])) != []            # a test statement names no gate


@needs_openssl
def test_the_signer_takes_a_payload_with_a_passing_gate_record_of_its_own(signer, no_temp, tmp_path, monkeypatch):
    """PASS for exactly the payload, record and run named, one record each; else nothing is signed."""
    key = _keypair(tmp_path / "keys", "release")
    monkeypatch.setattr(signer, "pi5_reader_problem", lambda _st: None)              # the pinned reader: its own test
    n = [0]

    def attempt(*gates, st=None, test=False):
        n[0] += 1
        d = tmp_path / ("a%d" % n[0])
        d.mkdir()
        s = Setup(d, dict(st or _payload_release(), sequence=1))
        paths = []
        for i, g in enumerate(gates):
            paths.append(d / ("gate-%d.json" % i))
            paths[-1].write_text(json.dumps(g), encoding="utf-8")
        try:
            return signer.sign(**s.kw(key_path=key, companion_gate_paths=paths, test=test, **({"release_pin": "sha256:" + "a" * 64} if test else {})))
        except signer.release.ReleaseRefused:
            assert s.written() == [] and not s.ledger.exists()
            raise
    other = "sha256:" + "9" * 64
    for gates in ((), (_payload_gate(verdict="FAIL"),), (_payload_gate(payload=other),), (_payload_gate(record="r"),),
                  (_payload_gate(run_id="r"),), (_payload_gate(), _payload_gate()), (_payload_gate(), _payload_gate(payload=other)),
                  (_payload_gate(gate="sdv-ota-gate/1"),), (_payload_gate(extra=1),), (_gate(),)):
        with pytest.raises(signer.release.ReleaseRefused, match="gate"):
            attempt(*gates)
    with pytest.raises(signer.release.ReleaseRefused, match="for no companion"):
        attempt(_payload_gate(), st=_st())
    with pytest.raises(signer.release.ReleaseRefused, match="--companion-gate is for a release"):
        attempt(_payload_gate(), st=_st("statement-test.json"), test=True)
    data = attempt(_payload_gate())[0].read_bytes()
    assert json.loads(data)["companions"] == [ID8] and data == signer.release.canonical(dict(_payload_release(), sequence=1))


@pytest.mark.parametrize("change", ["no run_id", "extra key"])
def test_a_bad_cloud_gate_is_refused(rel, change):
    st = _st()
    if change == "no run_id":
        del st["cloud_gate"]["run_id"]
    else:
        st["cloud_gate"]["extra"] = "x"
    assert rel.statement_problems(st) != []


def test_a_test_statement_with_a_cloud_gate_is_refused(rel):
    st = _st("statement-test.json")
    st["cloud_gate"] = _st()["cloud_gate"]
    assert rel.statement_problems(st) != []


def test_expired_is_at_not_after_and_after(rel):
    st = _st()
    edge = datetime.datetime(2099, 1, 31, 0, 0, 0, tzinfo=UTC)
    assert rel.expired(st, edge - datetime.timedelta(seconds=1)) is False
    assert rel.expired(st, edge) is True
    assert rel.expired(st, edge + datetime.timedelta(seconds=1)) is True


# --- the gate (no openssl) ------------------------------------------------------------------------------------------

def test_a_gate_record_that_matches_has_no_problem(rel):
    assert rel.gate_problems(_st(), _gate()) == []


@pytest.mark.parametrize("field, value, rule", [
    ("verdict", "FAIL", "PASS"),
    ("image_id", ID9, "image_id"),
    ("record", "20990101T-other-gate", "record"),
    ("run_id", "ota-s1-r2", "run id"),
])
def test_a_gate_record_that_does_not_match_is_a_problem(rel, field, value, rule):
    gate = _gate()
    gate[field] = value
    problems = rel.gate_problems(_st(), gate)
    assert len(problems) == 1 and rule in problems[0]


@pytest.mark.parametrize("field, value", [
    ("verdict", "pass"), ("verdict", "ok"), ("gate", "sdv-ota-gate/2"), ("image_id", "sha256:1"),
    ("record", "../x"), ("run_id", ""), ("extra", "x"),
    ("record", "x" * 65), ("run_id", "a/b"), ("image_id", "sha256:" + "G" * 64), ("verdict", None), ("gate", 1)])
def test_a_gate_record_outside_the_format_is_refused(rel, field, value):
    gate = _gate()
    gate[field] = value
    assert rel.gate_record_problems(gate) != []


def test_load_gate_refuses_a_duplicate_key(rel, tmp_path):
    p = tmp_path / "gate.json"
    p.write_text('{"verdict":"FAIL","verdict":"PASS"}', encoding="utf-8")
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.load_gate(p)
    assert "duplicate key" in str(exc.value)


@pytest.mark.parametrize("field, value", [
    ("verdict", "FAIL"), ("image_id", ID9), ("record", "20990101T-other-gate"), ("run_id", "ota-s1-r2")])
def test_sign_refuses_without_a_pass_for_exactly_this_statement_before_openssl(signer, no_openssl, tmp_path, field, value):
    gate = _gate()
    gate[field] = value
    s = Setup(tmp_path, _st(), gate)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "gate" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and not s.ledger.exists()


def test_sign_refuses_a_missing_gate_record_before_openssl(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st())
    s.gate.unlink()
    with pytest.raises(signer.release.ReleaseRefused):
        signer.sign(**s.kw())
    assert no_openssl == [] and s.written() == []


def test_sign_refuses_a_gate_record_outside_the_format_before_openssl(signer, no_openssl, tmp_path):
    gate = _gate()
    gate["verdict"] = "pass"
    s = Setup(tmp_path, _st(), gate)
    with pytest.raises(signer.release.ReleaseRefused):
        signer.sign(**s.kw())
    assert no_openssl == []


@pytest.mark.parametrize("change", ["gate sdv-ota-gate/2", "extra key", "gate deleted"])
def test_sign_refuses_a_matching_pass_outside_the_format_before_openssl(signer, no_openssl, tmp_path, change):
    gate = _gate()                           # PASS for exactly this image_id, record and run: only the format is wrong
    if change == "gate sdv-ota-gate/2":
        gate["gate"] = "sdv-ota-gate/2"
    elif change == "extra key":
        gate["extra"] = "x"
    else:
        del gate["gate"]
    s = Setup(tmp_path, _st(), gate)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "format" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and not s.ledger.exists()


def test_sign_refuses_a_release_with_a_companion_that_has_no_gate_before_openssl(signer, no_openssl, tmp_path):
    st = _st()
    st["companions"] = [ID8]                                        # and no gate for it
    s = Setup(tmp_path, st)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "companion" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and not s.ledger.exists()


def test_the_test_flag_must_match_the_statement(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st())
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(test=True))
    assert "test" in str(exc.value)
    (tmp_path / "t").mkdir()
    t = Setup(tmp_path / "t", _st("statement-test.json"))
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**t.kw(test=False))
    assert "test" in str(exc.value)
    assert no_openssl == []


def test_a_test_statement_needs_no_gate_but_still_reaches_the_key_rules(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st("statement-test.json"))
    s.gate.unlink()
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(test=True, release_pub=tmp_path / "rel.pub.pem"))   # no key file: refused at the key
    assert "key cannot be read" in str(exc.value) and no_openssl == []


@pytest.mark.parametrize("raw, want", [(b"unset\n", None), (b"sha256:" + b"a" * 64 + b"\n", "sha256:" + "a" * 64)])
def test_the_committed_pin_is_unset_or_a_pin(signer, tmp_path, raw, want):
    (tmp_path / "p").write_bytes(raw)
    assert signer.committed_pin(tmp_path / "p") == want


@pytest.mark.parametrize("raw", [b"", b"sha256:" + b"A" * 64, b"a" * 64, b"sha256:" + b"a" * 64 + b"\nunset\n", b"\xff", None])
def test_a_committed_pin_of_another_form_refuses_every_signing(signer, tmp_path, raw):
    if raw is not None:
        (tmp_path / "p").write_bytes(raw)
    with pytest.raises(signer.release.ReleaseRefused, match="release-key.pin"):
        signer.committed_pin(tmp_path / "p")


def test_the_cli_signs_under_the_committed_pin_and_the_file_of_the_tree_is_well_formed(signer, tmp_path, monkeypatch):
    signer.committed_pin()                                    # the tree's own file: read without a refusal
    pin, seen = "sha256:" + "a" * 64, {}
    (tmp_path / "p").write_text(pin + "\n", encoding="ascii")
    monkeypatch.setattr(signer, "RELEASE_PIN_FILE", tmp_path / "p")

    def sign(*_a, **kw):
        seen.update(kw)
        raise signer.release.ReleaseRefused(["stop here"])
    monkeypatch.setattr(signer, "sign", sign)
    assert signer.main(["sign", "--statement", "s", "--key", "k", "--ledger", "l", "--out", "o", "--test"]) == 2
    assert seen["release_pin"] == pin and seen["release_pub"] is None


@needs_openssl
def test_the_committed_pin_holds_whatever_release_pub_names(signer, no_temp, tmp_path):
    """The release key signs no test statement even when --release-pub names another key; a test key does, with no
    --release-pub; a release needs the pinned key; and R must be the pinned key."""
    rel_key, test_key = _keypair(tmp_path / "keys", "release"), _keypair(tmp_path / "keys", "test")
    rel_pub, test_pub = tmp_path / "keys" / "release.pub.pem", tmp_path / "keys" / "test.pub.pem"
    pin = signer.release.key_pin(rel_pub)
    n = [0]

    def attempt(name, key, **over):
        n[0] += 1
        d = tmp_path / ("a%d" % n[0])
        d.mkdir()
        s = Setup(d, dict(_st(name), sequence=1))
        return signer.sign(**s.kw(key_path=key, release_pin=pin, test=name == "statement-test.json", **over))
    with pytest.raises(signer.release.ReleaseRefused, match="signs no test statement"):
        attempt("statement-test.json", rel_key)
    with pytest.raises(signer.release.ReleaseRefused, match="--release-pub is not the release key"):
        attempt("statement-test.json", test_key, release_pub=test_pub)
    with pytest.raises(signer.release.ReleaseRefused, match="signs no test statement"):
        attempt("statement-test.json", rel_key, release_pub=test_pub)
    assert attempt("statement-test.json", test_key)[1].stat().st_size == 64
    with pytest.raises(signer.release.ReleaseRefused, match="release-key.pin names"):
        attempt("statement.json", test_key)
    assert attempt("statement.json", rel_key)[1].stat().st_size == 64


def test_a_test_statement_needs_the_release_public_key_before_openssl(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st("statement-test.json"))
    _fake_key(s.key)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(test=True))
    assert "--release-pub" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and not s.ledger.exists()


def test_sign_refuses_a_now_with_no_time_zone_before_anything(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st())
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(now=NOW.replace(tzinfo=None)))
    assert "time zone" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and not s.ledger.exists()


def test_verify_refuses_a_now_with_no_time_zone_before_openssl(rel, no_openssl):
    data = (FIX / "statement.canonical.json").read_bytes()
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(data, b"\0" * 64, FIX / "no.pub.pem", now=NOW.replace(tzinfo=None), pin=PIN0)
    assert "time zone" in str(exc.value) and no_openssl == []
    for not_a_time in ("2099-01-02T12:00:00Z", None):
        with pytest.raises(rel.ReleaseRefused):
            rel.aware(not_a_time)
    rel.aware(NOW.astimezone(datetime.timezone(datetime.timedelta(hours=1))))


# --- the signer's other refusals (no openssl) -----------------------------------------------------------------------

def test_verify_refuses_an_empty_pin(rel, monkeypatch):
    """A falsy pin is no pin, never a pass (ota-lite feeds it from the manifest)."""
    monkeypatch.setattr(rel, "public_key_der", lambda *a, **k: b"\x30" * 44)
    monkeypatch.setattr(rel, "verify_signature", lambda *a, **k: True)
    data = (FIX / "statement.canonical.json").read_bytes()
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(data, b"\0" * 64, "/k.pub.pem", now=NOW, pin="")
    assert "pinned" in str(exc.value)


def test_sign_refuses_a_not_after_already_past(signer, no_openssl, tmp_path):
    st = _st()
    s = Setup(tmp_path, st)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(now=datetime.datetime(2099, 1, 31, 0, 0, 0, tzinfo=UTC)))
    assert "not_after" in str(exc.value) and no_openssl == []


def _fake_key(path: Path, mode: int = 0o600) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not a key: a placeholder that only the file rules read\n", encoding="utf-8")
    os.chmod(str(path), mode)
    return path


def _past_the_ledger(signer: Any, s: Any, **over: Any) -> Any:
    """sign() up to openssl, which the no_openssl fixture stops: the refusal, or None when every rule before openssl
    passed."""
    try:
        signer.sign(**s.kw(**over))
    except signer.release.ReleaseRefused as exc:
        return exc
    except AssertionError as exc:
        assert "openssl was called" in str(exc)
        return None
    raise AssertionError("sign returned with openssl stopped")


@pytest.mark.parametrize("seq, refused", [(1, False), (2, True), (7, True)])
def test_s1_an_empty_ledger_signs_only_1(signer, no_openssl, no_temp, tmp_path, seq, refused):
    """S1: the first sequence ever is 1; anything else is refused before anything is written."""
    s = Setup(tmp_path, dict(_st(), sequence=seq))
    _fake_key(s.key)
    exc = _past_the_ledger(signer, s)
    if refused:
        assert exc is not None and str(exc).startswith("the sequence must be the ledger's highest + 1 (1); for a new key")
    else:
        assert exc is None
    assert s.written() == [] and not s.ledger.exists()


@pytest.mark.parametrize("seq, refused", [(8, False), (6, True), (7, True), (9, True), (10, True)])
def test_s2_a_ledger_at_7_signs_only_8(signer, no_openssl, no_temp, tmp_path, seq, refused):
    """S2: highest + 1 exactly: equal, below and a gap above are refused with the + 1 reason, nothing appended."""
    s = Setup(tmp_path, dict(_st(), sequence=seq))
    _fake_key(s.key)
    body = _below(s, upto=7)
    exc = _past_the_ledger(signer, s)
    if refused:
        assert exc is not None and str(exc) == "the sequence must be the ledger's highest + 1 (8)"
    else:
        assert exc is None
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body


def test_s3_the_kinds_count_apart(signer, no_openssl, no_temp, tmp_path):
    """S3: a test ledger at 3 signs test 4 while the release ledger is at 1 (one ledger per key and kind)."""
    s = Setup(tmp_path, dict(_st("statement-test.json"), sequence=4))
    _fake_key(s.key)
    release_ledger = tmp_path / "release-ledger.jsonl"
    release_ledger.write_text(_line(1), encoding="utf-8")
    _below(s, test=True, upto=3)
    assert _past_the_ledger(signer, s, test=True, gate_path=None, release_pub=tmp_path / "rel.pub.pem") is None
    (tmp_path / "r").mkdir()
    r = Setup(tmp_path / "r", dict(_st(), sequence=4))
    _fake_key(r.key)
    exc = _past_the_ledger(signer, r, ledger_path=release_ledger)
    assert exc is not None and "highest + 1 (2)" in str(exc)


def test_read_ledger(signer, tmp_path):
    p = tmp_path / "ledger.jsonl"
    assert signer.read_ledger(p, False) == 0
    p.write_text(_line(3) + _line(9) + _line(4), encoding="utf-8")
    assert signer.read_ledger(p, False) == 9
    assert signer.read_ledger(p, False, PIN0) == 9
    p.write_text(_line(3) + "\n" + _line(5), encoding="utf-8")      # a blank line between entries is skipped
    assert signer.read_ledger(p, False) == 5
    p.write_text(_line(2, test=True), encoding="utf-8")
    assert signer.read_ledger(p, True, PIN0) == 2


@pytest.mark.parametrize("body", [_line(3) + "not json\n", _line("9"), _line(True), "[3]\n",
                                  '{"sequence": 3, "sequence": 1, "test": false, "key": "%s"}\n' % PIN0])
def test_a_ledger_that_cannot_be_read_is_refused(signer, tmp_path, body):
    p = tmp_path / "ledger.jsonl"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(signer.release.ReleaseRefused):
        signer.read_ledger(p, False)


@pytest.mark.parametrize("body, test, pin, rule", [
    ('{"sequence": 3}\n', False, None, "no key or no kind"),
    ('{"sequence": 3, "test": false}\n', False, None, "no key or no kind"),
    ('{"sequence": 3, "key": "%s"}\n' % PIN0, False, None, "no key or no kind"),
    (_line(3, test="false"), False, None, "no key or no kind"),
    (_line(3, key="sha256:a"), False, None, "no key or no kind"),
    (_line(3), True, None, "release ledger"),
    (_line(3, test=True), False, None, "test key's"),
    (_line(3) + _line(4, test=True), False, None, "test key's"),
    (_line(3), False, "sha256:" + "b" * 64, "another key's"),
    (_line(3) + _line(4, key="sha256:" + "b" * 64), False, PIN0, "another key's"),
])
def test_a_ledger_of_another_key_or_kind_is_refused(signer, tmp_path, body, test, pin, rule):
    p = tmp_path / "ledger.jsonl"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.read_ledger(p, test, pin)
    assert rule in str(exc.value)


def test_a_ledger_over_its_bound_is_refused(signer, tmp_path):
    p = tmp_path / "ledger.jsonl"
    body, n = b"", 0                                  # distinct sequences: a sequence twice is refused (S6)
    while len(body) + len(_line(n + 1)) <= signer.LEDGER_MAX_BYTES:
        n += 1
        body += _line(n).encode("ascii")
    p.write_bytes(body)
    assert signer.read_ledger(p, False) == n
    with open(str(p), "ab") as f:
        f.write(b" " * (signer.LEDGER_MAX_BYTES + 1 - p.stat().st_size))
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.read_ledger(p, False)
    assert "over" in str(exc.value)


@pytest.mark.parametrize("body", [_line(3) + _line(3), _line(1) + _line(2) + _line(1), _line(2) + "\n" + _line(2)],
                         ids=["3 then 3", "1 again after 2", "2 twice around a blank line"])
def test_s6_a_ledger_holding_one_sequence_twice_is_refused(signer, no_openssl, no_temp, tmp_path, body):
    """S6: with + 1 exact a sequence signed twice is a ledger no later signing can trust."""
    p = tmp_path / "ledger.jsonl"
    p.write_text(body, encoding="utf-8")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.read_ledger(p, False)
    assert "twice" in str(exc.value)
    s = Setup(tmp_path, dict(_st(), sequence=4))
    _fake_key(s.key)
    exc2 = _past_the_ledger(signer, s, ledger_path=p)
    assert exc2 is not None and "twice" in str(exc2) and s.written() == [] and p.read_text(encoding="utf-8") == body


def test_s5_a_second_signing_while_the_lock_is_held_is_refused(signer, no_openssl, no_temp, tmp_path):
    """S5: the ledger is locked from its read to its append; a signing that finds it held appends nothing."""
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    body = _below(s)
    held = signer._lock_ledger(s.ledger)
    try:
        exc = _past_the_ledger(signer, s)
    finally:
        signer._unlock_ledger(held)
    assert exc is not None and "locked" in str(exc)
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body and no_openssl == []
    assert _past_the_ledger(signer, s) is None          # released: the same signing passes every rule up to openssl


def test_s5_sign_itself_holds_the_lock_while_it_reads_the_ledger(signer, no_openssl, no_temp, tmp_path, monkeypatch):
    """S5, from inside: at the ledger's read the lock is held by sign() itself, so a second taker is refused."""
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    _below(s)
    real = signer.last_entry
    seen: List[str] = []

    def read_ledger(*args: Any, **kw: Any) -> Any:
        with pytest.raises(signer.release.ReleaseRefused) as exc:
            signer._lock_ledger(s.ledger)
        seen.append(str(exc.value))
        return real(*args, **kw)

    monkeypatch.setattr(signer, "last_entry", read_ledger)
    assert _past_the_ledger(signer, s) is None
    assert seen and all("locked" in t for t in seen)


@pytest.mark.skipif(os.name != "posix", reason="O_NOFOLLOW is POSIX's")
def test_n7_a_ledger_lock_file_that_is_a_link_is_refused(signer, tmp_path):
    """<ledger>.lock is opened without following a link."""
    ledger = tmp_path / "ledger.jsonl"
    target = tmp_path / "elsewhere"
    target.write_bytes(b"")
    os.symlink(str(target), str(tmp_path / ("ledger.jsonl" + signer.LOCK_SUFFIX)))
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer._lock_ledger(ledger)
    assert "cannot be opened" in str(exc.value)


@pytest.mark.skipif(not os.path.isdir("/proc/self/fd"), reason="counts the descriptors in /proc/self/fd")
def test_n8_a_refused_ledger_lock_leaves_no_descriptor_open(signer, tmp_path):
    """The lock refused because another signing holds it closes the descriptor it opened."""
    ledger = tmp_path / "ledger.jsonl"
    held = signer._lock_ledger(ledger)
    try:
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(3):
            with pytest.raises(signer.release.ReleaseRefused):
                signer._lock_ledger(ledger)
        assert len(os.listdir("/proc/self/fd")) == before
    finally:
        signer._unlock_ledger(held)


def test_sign_refuses_a_test_statement_into_a_release_ledger_before_openssl(signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st("statement-test.json"))
    _fake_key(s.key)
    s.ledger.write_text(_line(1), encoding="utf-8")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(test=True, release_pub=tmp_path / "rel.pub.pem"))
    assert "release ledger" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and s.ledger.read_text(encoding="utf-8") == _line(1)


def test_the_ledger_append_is_synced(signer, monkeypatch, tmp_path):
    p = tmp_path / "ledger.jsonl"
    seen = []
    real = os.fsync

    def fsync(fd: int) -> None:
        seen.append(os.fstat(fd).st_size)     # the line is in the file when it is synced
        real(fd)

    monkeypatch.setattr(signer.os, "fsync", fsync)
    signer._append_ledger(p, _line(1).encode("ascii"))
    assert seen == [len(_line(1))]


@pytest.mark.skipif(os.name != "posix", reason="symbolic links need privileges on Windows")
def test_a_ledger_that_is_a_link_is_refused(signer, tmp_path):
    (tmp_path / "real.jsonl").write_text("", encoding="utf-8")
    (tmp_path / "ledger.jsonl").symlink_to(tmp_path / "real.jsonl")
    with pytest.raises(signer.release.ReleaseRefused):
        signer.read_ledger(tmp_path / "ledger.jsonl", False)


def test_a_key_inside_the_repo_is_refused(rel, signer, no_openssl, tmp_path):
    s = Setup(tmp_path, _st())
    inside = FIX / "statement.json"          # any file of the repo: the rule is by place, before the file is read
    with pytest.raises(rel.ReleaseRefused) as exc:
        signer.sign(**s.kw(key_path=inside))
    assert "inside the repo" in str(exc.value) and no_openssl == []
    assert any("inside the repo" in p for p in rel.key_problems(inside, test=True))


@pytest.mark.skipif(os.name != "posix", reason="the mode bits say nothing of a Windows ACL")
@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o610, 0o601])
def test_a_key_readable_by_others_is_refused(rel, no_temp, tmp_path, mode):
    key = _fake_key(tmp_path / "k.pem", mode)
    problems = rel.key_problems(key, test=False)
    assert len(problems) == 1 and "group or others" in problems[0]
    os.chmod(str(key), 0o600)
    assert rel.key_problems(key, test=False) == []
    os.chmod(str(key), 0o400)
    assert rel.key_problems(key, test=False) == []


@pytest.mark.skipif(os.name != "posix", reason="symbolic links need privileges on Windows")
def test_a_key_that_is_a_link_or_not_a_file_is_refused(rel, no_temp, tmp_path):
    key = _fake_key(tmp_path / "k.pem")
    (tmp_path / "link.pem").symlink_to(key)
    assert rel.key_problems(tmp_path / "link.pem", test=False) != []
    assert rel.key_problems(tmp_path, test=False) != []
    assert rel.key_problems(tmp_path / "missing.pem", test=False) != []


def test_a_production_key_under_a_temp_directory_is_refused_a_test_key_is_not(rel, monkeypatch, tmp_path):
    key = _fake_key(tmp_path / "k.pem")
    monkeypatch.setattr(rel, "temp_roots", lambda: [tmp_path.resolve()])
    problems = rel.key_problems(key, test=False)
    assert len(problems) == 1 and "temp" in problems[0]
    assert rel.key_problems(key, test=True) == []


def test_sign_holds_the_temp_rule_for_a_release_key_only(signer, no_openssl, monkeypatch, tmp_path):
    monkeypatch.setattr(signer.release, "temp_roots", lambda: [tmp_path.resolve()])
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "temp" in str(exc.value) and no_openssl == [] and not s.ledger.exists()
    (tmp_path / "t").mkdir()
    t = Setup(tmp_path / "t", _st("statement-test.json"))
    _fake_key(t.key)
    with pytest.raises(AssertionError):      # past every key rule, to openssl, which the fixture stops
        signer.sign(**t.kw(test=True, release_pub=tmp_path / "rel.pub.pem"))
    assert len(no_openssl) == 1


def test_a_key_ledger_or_output_inside_a_git_work_tree_is_refused(rel, signer, no_openssl, no_temp, tmp_path):
    tree = tmp_path / "checkout"
    (tree / "deep").mkdir(parents=True)
    (tree / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")      # a worktree's .git is a file
    key = _fake_key(tree / "deep" / "k.pem")
    assert rel.in_work_tree(key) and rel.in_work_tree(tree) and not rel.in_work_tree(tmp_path)
    assert any("work tree" in p for p in rel.key_problems(key, test=True))
    s = Setup(tmp_path, _st())
    with pytest.raises(rel.ReleaseRefused) as exc:
        signer.sign(**s.kw(key_path=key))
    assert "work tree" in str(exc.value)
    _fake_key(s.key)
    for over in (dict(out_dir=tree / "deep"), dict(ledger_path=tree / "deep" / "ledger.jsonl")):
        with pytest.raises(rel.ReleaseRefused) as exc:
            signer.sign(**s.kw(**over))
        assert "work tree" in str(exc.value)
    assert no_openssl == [] and s.written() == [] and list((tree / "deep").iterdir()) == [key]


OWN = "S-1-5-21-1-2-3-1001"


@pytest.mark.parametrize("acl,ok", [
    ("D:PAI(A;;FA;;;SY)(A;;FA;;;BA)(A;;FA;;;%s)" % OWN, True), ("D:(A;ID;FA;;;%s)" % OWN, True),
    ("D:(A;ID;FA;;;SY)(A;ID;FA;;;OW)", True), ("D:P(D;;FA;;;WD)(A;;FA;;;%s)" % OWN, True),
    ("D:AI(A;ID;FA;;;SY)(A;ID;0x1200a9;;;BU)(A;ID;FA;;;%s)" % OWN, False),       # Users: read
    ("D:(A;;0x1301bf;;;AU)", False), ("D:(A;;FR;;;WD)", False), ("D:(A;;FA;;;S-1-5-21-1-2-3-1002)", False),
    ("D:NO_ACCESS_CONTROL", False), ("D:P", False), ("", False), ("O:BAD:(A;;FA;;;SY)", False),
    ('D:(XA;;FR;;;WD;(@User.x == "1"))', False), ("D:(A;;FA;;;%s)junk" % OWN, False)])
def test_a_windows_access_list_holds_this_user_system_and_administrators_only(rel, acl, ok):
    assert (rel.acl_problem(acl, OWN) is None) is ok
    assert rel.acl_problem(acl, "") is not None                 # the user's own SID could not be read


@pytest.mark.skipif(os.name != "nt", reason="a Windows ACL")
def test_a_key_whose_windows_acl_lets_in_others_is_refused_and_never_opened(rel, no_temp, tmp_path, monkeypatch):
    key = _fake_key(tmp_path / "k.pem")

    def icacls(*args):
        subprocess.run(["icacls", str(key)] + list(args), check=True, stdout=subprocess.DEVNULL)
    real = open

    def guarded(file, *a, **kw):
        assert str(file) != str(key), "the key was opened"
        return real(file, *a, **kw)
    monkeypatch.setattr("builtins.open", guarded)
    icacls("/inheritance:r", "/grant:r", "*%s:F" % rel._own_sid(), "*S-1-5-18:F", "*S-1-5-32-544:F")
    assert rel.key_problems(key, test=False) == []
    icacls("/grant", "*S-1-5-32-545:R")
    problems = rel.key_problems(key, test=False)
    assert len(problems) == 1 and "another account" in problems[0]
    monkeypatch.setattr(rel, "_acl_of", lambda p: (_ for _ in ()).throw(OSError(5, "no")))
    assert "cannot be read" in rel.key_problems(key, test=False)[0]


@needs_openssl
def test_verify_uses_the_key_it_pinned_when_the_file_changes_under_it(rel, tmp_path, monkeypatch):
    """The key file is swapped right after its one read: the statement is judged under the pinned key all the same."""
    mine, other = _keypair(tmp_path / "pinned"), _keypair(tmp_path / "other")
    pub = tmp_path / "pinned" / "k.pub.pem"
    pin, data, real = rel.key_pin(pub), rel.canonical(_st()), rel.public_key_der
    good = pub.read_bytes()

    def read_then_swap(key, private=False, openssl="openssl"):
        der = real(key, private, openssl)
        pub.write_bytes((tmp_path / "other" / "k.pub.pem").read_bytes())
        return der
    monkeypatch.setattr(rel, "public_key_der", read_then_swap)
    with pytest.raises(rel.ReleaseRefused, match="does not verify"):
        rel.verify(data, rel.sign_bytes(data, other), pub, NOW, pin=pin)
    pub.write_bytes(good)
    assert rel.verify(data, rel.sign_bytes(data, mine), pub, NOW, pin=pin)["image_id"] == _st()["image_id"]


def test_a_key_under_a_temp_directory_the_environment_names_is_refused(rel, monkeypatch, tmp_path):
    import tempfile
    d = tmp_path / "envtmp"
    key = _fake_key(d / "k.pem")
    (tmp_path / "elsewhere").mkdir()                       # on Windows the key's ACL is saved under it
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path / "elsewhere"))
    for var in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.delenv(var, raising=False)
    assert rel.key_problems(key, test=False) == []         # no variable names it yet
    for var in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(var, str(d))
        assert rel.key_problems(key, test=False) != [] and rel.key_problems(key, test=True) == []
        monkeypatch.delenv(var)


def test_temp_roots_holds_the_system_temp_directory(rel):
    import tempfile
    assert Path(tempfile.gettempdir()).resolve() in rel.temp_roots()


def test_an_output_inside_the_repo_or_over_a_file_is_refused(signer, no_openssl, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(out_dir=FIX))
    assert "inside the repo" in str(exc.value)
    (s.out / "statement.sig").write_bytes(b"old")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "exists" in str(exc.value)
    assert (s.out / "statement.sig").read_bytes() == b"old" and no_openssl == []
    (s.out / "statement.sig").unlink()
    (s.out / "statement.json").write_bytes(b"old")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "statement.json exists" in str(exc.value)
    assert s.written() == ["statement.json"] and not s.ledger.exists() and no_openssl == []


@pytest.mark.skipif(os.name != "posix", reason="symbolic links need privileges on Windows")
def test_a_dangling_link_at_an_output_path_is_refused_before_the_ledger(signer, no_openssl, no_temp, tmp_path):
    """A link to nothing is an output that exists; O_EXCL would fail only after the
    ledger had spent the sequence."""
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    body = _below(s)
    (s.out / "statement.json").symlink_to(tmp_path / "gone")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "statement.json exists" in str(exc.value)
    assert s.ledger.read_text(encoding="utf-8") == body and no_openssl == []


def test_a_missing_output_directory_is_refused_before_the_ledger(signer, no_openssl, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(out_dir=tmp_path / "missing"))
    assert "does not exist" in str(exc.value)
    assert not s.ledger.exists() and no_openssl == [] and not (tmp_path / "missing").exists()


def test_a_ledger_inside_the_repo_is_refused(signer, no_openssl, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _fake_key(s.key)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(ledger_path=FIX / "ledger.jsonl"))
    assert "inside the repo" in str(exc.value) and no_openssl == []


def test_a_statement_that_fails_the_schema_is_refused_before_the_gate(signer, no_openssl, tmp_path):
    st = _st()
    del st["not_after"]
    s = Setup(tmp_path, st)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "not_after" in str(exc.value) and no_openssl == []


def test_openssl_problem_names_a_missing_or_old_openssl(rel, monkeypatch):
    class Done:
        def __init__(self, out: bytes, rc: int = 0) -> None:
            self.stdout, self.stderr, self.returncode = out, b"", rc

    answers = {"version": Done(b"OpenSSL 1.1.0l  10 Sep 2019\n"), "list": Done(b"Name: OpenSSL ED25519 algorithm\n")}
    monkeypatch.setattr(rel, "_run", lambda argv, data=None: answers[argv[1]])
    assert "3.0" in str(rel.openssl_problem())
    answers["version"] = Done(b"OpenSSL 1.1.1w  11 Sep 2023\n")     # lists Ed25519, but its pkeyutl has no -rawin
    assert "3.0" in str(rel.openssl_problem())
    answers["version"] = Done(b"LibreSSL 3.3.6\n")
    assert "LibreSSL" in str(rel.openssl_problem())
    answers["version"] = Done(b"OpenSSL 3.0.13 30 Jan 2024\n")
    answers["list"] = Done(b"Name: OpenSSL RSA method\n")
    assert "Ed25519" in str(rel.openssl_problem())
    answers["list"] = Done(b"Name: OpenSSL ED25519 algorithm\n")
    assert rel.openssl_problem() is None
    answers["version"] = Done(b"OpenSSL 3.0.13 30 Jan 2024\n", rc=1)    # the right words and a failed exit
    assert rel.openssl_problem() is not None

    def missing(argv: Any, data: Any = None) -> Any:
        raise rel.ReleaseRefused(["openssl is not found"])

    monkeypatch.setattr(rel, "_run", missing)
    assert "not found" in str(rel.openssl_problem())


def test_an_openssl_that_cannot_be_run_is_a_refusal(rel, monkeypatch):
    def denied(*a: Any, **k: Any) -> Any:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(rel.subprocess, "run", denied)
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel._run(["openssl", "version"])
    assert "cannot be run" in str(exc.value) and "Permission denied" in str(exc.value)
    assert "cannot be run" in str(rel.openssl_problem())


def test_a_temp_directory_that_cannot_be_made_is_a_refusal(rel, no_openssl, tmp_path):
    missing = str(tmp_path / "missing")
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.sign_bytes(b"{}", tmp_path / "k.pem", workdir=missing)
    assert "no temp directory" in str(exc.value)
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify_signature(b"{}", b"\0" * 64, tmp_path / "k.pub.pem", workdir=missing)
    assert "no temp directory" in str(exc.value) and no_openssl == []


# --- with openssl ---------------------------------------------------------------------------------------------------

@pytest.fixture()
def signed(signer, rel, no_temp, tmp_path):
    """A production statement signed with a test key made in tmp, through the signer's whole path."""
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    _below(s, pin=rel.key_pin(s.pub))                   # 1 to 6 signed before: the fixture's 7 is the next
    st_path, sig_path = signer.sign(**s.kw())
    return s, st_path, sig_path


@needs_openssl
def test_sign_writes_the_canonical_statement_and_a_signature_that_verifies(rel, signed):
    s, st_path, sig_path = signed
    assert st_path == s.out / "statement.json" and sig_path == s.out / "statement.sig"
    data, sig = st_path.read_bytes(), sig_path.read_bytes()
    assert data == (FIX / "statement.canonical.json").read_bytes()
    assert len(sig) == 64
    assert rel.verify_signature(data, sig, s.pub) is True
    assert rel.verify(data, sig, s.pub, now=NOW, pin=rel.key_pin(s.pub)) == _st()
    work = s.tmp / "work"
    work.mkdir()
    assert rel.verify(data, sig, s.pub, now=NOW, pin=rel.key_pin(s.pub), workdir=str(work)) == _st()
    assert list(work.iterdir()) == []         # the message's temp directory went under workdir and is gone
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(data, sig, s.pub, now=NOW, pin=rel.key_pin(s.pub), workdir=str(s.tmp / "missing"))
    assert "no temp directory" in str(exc.value)          # workdir is the one used, not the system's
    assert s.written() == ["statement.json", "statement.sig"]


@needs_openssl
def test_sign_appends_the_ledger_and_then_refuses_the_same_sequence(signer, signed):
    s, st_path, _sig = signed
    lines = s.ledger.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 7
    entry = json.loads(lines[-1])
    assert entry["sequence"] == 7 and entry["image_id"] == ID1 and entry["test"] is False
    assert entry["key"] == signer.release.key_pin(s.pub) and entry["signed"] == "2099-01-02T12:00:00Z"
    assert entry["statement_sha256"] == "sha256:" + hashlib.sha256(st_path.read_bytes()).hexdigest()
    again = s.tmp / "out2"
    again.mkdir()
    _dump(s.statement, dict(_st(), version="9.9.9"))
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(out_dir=again))
    assert "highest + 1 (8)" in str(exc.value) and list(again.iterdir()) == []


@needs_openssl
def test_s4_seven_then_eight_into_one_ledger_keep_both_lines(signer, rel, no_temp, tmp_path):
    """S4: the second signing appends; the first line stays."""
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    body = _below(s, pin=rel.key_pin(s.pub))
    signer.sign(**s.kw())
    _dump(s.statement, dict(_st(), sequence=8))
    out2 = tmp_path / "out2"
    out2.mkdir()
    signer.sign(**s.kw(out_dir=out2))
    text = s.ledger.read_text(encoding="utf-8")
    assert text.startswith(body)
    assert [json.loads(ln)["sequence"] for ln in text.splitlines()] == [1, 2, 3, 4, 5, 6, 7, 8]


@needs_openssl
def test_a_test_statement_signs_with_no_gate(signer, rel, tmp_path):
    s = Setup(tmp_path, _st("statement-test.json"))
    s.gate.unlink()
    _keypair(s.key.parent)
    release_key = _keypair(tmp_path / "release", "r")
    st_path, sig_path = signer.sign(**s.kw(gate_path=None, test=True, release_pub=release_key.with_name("r.pub.pem")))
    data, sig = st_path.read_bytes(), sig_path.read_bytes()
    pin = rel.key_pin(s.pub)
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(data, sig, s.pub, now=NOW, pin=pin)
    assert "test" in str(exc.value)
    assert rel.verify(data, sig, s.pub, now=NOW, pin=pin, allow_test=True)["test"] is True
    assert json.loads(s.ledger.read_text(encoding="utf-8"))["test"] is True


@needs_openssl
def test_the_release_key_signs_no_test_statement(signer, tmp_path):
    s = Setup(tmp_path, _st("statement-test.json"))
    _keypair(s.key.parent)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(gate_path=None, test=True, release_pub=s.pub))
    assert "release key signs no test statement" in str(exc.value)
    assert s.written() == [] and not s.ledger.exists()


@needs_openssl
def test_a_release_with_another_release_key_is_refused(signer, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    body = _below(s, pin=signer.release.key_pin(s.pub))
    other = _keypair(tmp_path / "release", "r")
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(release_pub=other.with_name("r.pub.pem")))
    assert "not the release key" in str(exc.value)
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body
    assert signer.sign(**s.kw(release_pub=s.pub))[1].stat().st_size == 64


@needs_openssl
def test_a_ledger_of_another_key_is_refused(signer, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    body = _below(s)                                     # the right kind and 7 the next sequence, but PIN0's
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "another key's" in str(exc.value)
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body


@needs_openssl
def test_an_output_write_that_fails_names_the_spent_sequence(signer, monkeypatch, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    _below(s, pin=signer.release.key_pin(s.pub))
    real = signer._write_new
    calls = []

    def second_fails(path: Path, data: bytes) -> None:
        calls.append(path.name)
        if len(calls) == 2:
            raise OSError(28, "No space left on device")
        real(path, data)

    monkeypatch.setattr(signer, "_write_new", second_fails)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "sequence 7 is in the ledger and is not signed again" in str(exc.value) and "No space" in str(exc.value)
    assert calls == ["statement.json", "statement.sig"] and s.written() == []
    text = s.ledger.read_text(encoding="utf-8")
    assert len(text.splitlines()) == 7
    monkeypatch.setattr(signer, "_write_new", real)                     # the same command again: the two files, no new line
    st_path, sig_path = signer.sign(**s.kw())
    signer.release.verify(st_path.read_bytes(), sig_path.read_bytes(), s.pub, now=NOW, pin=signer.release.key_pin(s.pub))
    assert s.ledger.read_text(encoding="utf-8") == text


@needs_openssl
def test_a_new_keys_ledger_goes_on_from_the_old_ones_sequence_once(signer, no_temp, tmp_path):
    """--continue-from N: the first statement of an empty ledger is N + 1 and says so; the next needs no word, and a ledger
    with an entry takes none. The outputs lost after the append are written again with it or without."""
    s = Setup(tmp_path, dict(_st(), sequence=8))
    _keypair(s.key.parent)
    for n in (6, 8, 0, -1, signer.release.SEQUENCE_MAX):
        with pytest.raises(signer.release.ReleaseRefused):
            signer.sign(**s.kw(continue_from=n))
    assert not s.ledger.exists() and s.written() == []
    signer.sign(**s.kw(continue_from=7))
    entry = json.loads(s.ledger.read_text(encoding="utf-8"))
    assert (entry["sequence"], entry["continues"]) == (8, 7)
    text, files = s.ledger.read_bytes(), {p.name: p.read_bytes() for p in s.out.iterdir()}
    for again in (7, None):
        for p in s.out.iterdir():
            p.unlink()                                                      # the outputs were never written
        signer.sign(**s.kw(continue_from=again))
        assert s.ledger.read_bytes() == text and {p.name: p.read_bytes() for p in s.out.iterdir()} == files
    for p in s.out.iterdir():
        p.unlink()
    with pytest.raises(signer.release.ReleaseRefused):
        signer.sign(**s.kw(continue_from=6))
    out2 = tmp_path / "out2"
    out2.mkdir()
    _dump(s.statement, dict(_st(), sequence=9))
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw(out_dir=out2, continue_from=8))
    assert "empty ledger" in str(exc.value)
    signer.sign(**s.kw(out_dir=out2))
    assert [json.loads(ln)["sequence"] for ln in s.ledger.read_text(encoding="utf-8").splitlines()] == [8, 9]


def test_a_ledger_line_cut_short_by_a_full_disk_is_taken_back(signer, monkeypatch, tmp_path):
    p = tmp_path / "ledger.jsonl"
    p.write_text(_line(1), encoding="utf-8")
    real, n = os.write, []

    def write(fd: int, data: Any) -> int:
        n.append(1)
        if len(n) == 2:
            raise OSError(28, "No space left on device")
        return real(fd, bytes(data)[:10])
    monkeypatch.setattr(os, "write", write)
    with pytest.raises(OSError):
        signer._append_ledger(p, _line(2).encode("ascii"))
    monkeypatch.setattr(os, "write", real)
    assert signer.read_ledger(p, False) == 1 and p.read_text(encoding="utf-8") == _line(1)


def test_a_write_the_system_takes_in_parts_is_written_whole(signer, monkeypatch, tmp_path):
    real = os.write
    monkeypatch.setattr(os, "write", lambda fd, data: real(fd, bytes(data)[:7]))
    signer._write_new(tmp_path / "statement.sig", b"s" * 64)
    assert (tmp_path / "statement.sig").read_bytes() == b"s" * 64


@needs_openssl
def test_key_pin_is_the_sha256_of_the_public_keys_der(rel, tmp_path):
    key = _keypair(tmp_path)
    der = _openssl("pkey", "-in", str(key), "-pubout", "-outform", "DER")
    pin = "sha256:" + hashlib.sha256(der).hexdigest()
    assert rel.key_pin(key, private=True) == pin
    assert rel.key_pin(tmp_path / "k.pub.pem") == pin
    assert len(der) == 44


@needs_openssl
def test_verify_refuses(rel, signed, tmp_path):
    s, st_path, sig_path = signed
    data, sig = st_path.read_bytes(), sig_path.read_bytes()
    other = _keypair(tmp_path / "other", "o")
    flipped = bytearray(data)
    flipped[data.index(b'"sequence":7') + 11] = ord("8")
    bad_sig = bytes([sig[0] ^ 1]) + sig[1:]
    cases = [
        (dict(data=bytes(flipped)), "signature"),
        (dict(signature=bad_sig), "signature"),
        (dict(signature=sig[:63]), "64 bytes"),
        (dict(public_key=other.with_name("o.pub.pem"), pin=rel.key_pin(other.with_name("o.pub.pem"))), "signature"),
        (dict(pin="sha256:" + "0" * 64), "pin"),
        (dict(now=datetime.datetime(2099, 1, 31, tzinfo=UTC)), "not_after"),
        (dict(data=data + b"x" * 4096), "4096"),
    ]
    for over, rule in cases:
        kw: Dict[str, Any] = dict(data=data, signature=sig, public_key=s.pub, now=NOW, pin=rel.key_pin(s.pub))
        kw.update(over)
        with pytest.raises(rel.ReleaseRefused) as exc:
            rel.verify(**kw)
        assert rule in str(exc.value), (over, str(exc.value))
    assert rel.verify(data, sig, s.pub, now=NOW, pin=rel.key_pin(s.pub)) == _st()


@needs_openssl
def test_verify_refuses_signed_bytes_that_are_not_canonical_or_not_in_the_schema(rel, no_temp, tmp_path):
    key = _keypair(tmp_path)
    pub = tmp_path / "k.pub.pem"
    pin = rel.key_pin(pub)
    pretty = json.dumps(_st(), indent=1).encode("ascii")
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(pretty, rel.sign_bytes(pretty, key), pub, now=NOW, pin=pin)
    assert "canonical" in str(exc.value)
    st = _st()
    del st["cloud_gate"]
    raw = rel.canonical(st)
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(raw, rel.sign_bytes(raw, key), pub, now=NOW, pin=pin)
    assert "cloud_gate" in str(exc.value)


@needs_openssl
def test_a_key_of_another_algorithm_is_refused(signer, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent, "k", algorithm="ec")
    body = _below(s)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "Ed25519" in str(exc.value)
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body


@needs_openssl
def test_verify_refuses_a_public_key_of_another_algorithm_whatever_the_pin(rel, signed, tmp_path):
    s, st_path, sig_path = signed
    _keypair(tmp_path / "ec", "e", algorithm="ec")
    with pytest.raises(rel.ReleaseRefused) as exc:
        rel.verify(st_path.read_bytes(), sig_path.read_bytes(), tmp_path / "ec" / "e.pub.pem", now=NOW, pin=PIN0)
    assert "Ed25519" in str(exc.value)


@needs_openssl
def test_a_signature_that_fails_its_own_check_writes_nothing(signer, monkeypatch, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    body = _below(s, pin=signer.release.key_pin(s.pub))
    monkeypatch.setattr(signer.release, "verify_signature", lambda *a, **k: False)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "own check" in str(exc.value)
    assert s.written() == [] and s.ledger.read_text(encoding="utf-8") == body


@needs_openssl
def test_the_ledger_is_written_before_the_outputs(signer, monkeypatch, no_temp, tmp_path):
    s = Setup(tmp_path, _st())
    _keypair(s.key.parent)
    _below(s, pin=signer.release.key_pin(s.pub))

    def fail(path: Any, line: bytes) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(signer, "_append_ledger", fail)
    with pytest.raises(signer.release.ReleaseRefused) as exc:
        signer.sign(**s.kw())
    assert "ledger cannot be written" in str(exc.value) and "No space" in str(exc.value)
    assert s.written() == []


def _cli(*args: str, env: Any = None) -> subprocess.CompletedProcess:
    e = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    e.update(env or {})
    return subprocess.run([sys.executable, str(OTA_DIR / "sign_release.py")] + list(args), stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=120, env=e, universal_newlines=True)


@needs_openssl
def test_the_cli_signs_verifies_and_pins(tmp_path):
    keys = tmp_path / "keys"
    _keypair(keys)
    s = Setup(tmp_path, _st())
    _below(s, pin=_import("release").key_pin(keys / "k.pub.pem"))
    common = ["--ledger", str(s.ledger), "--out", str(s.out), "--key", str(keys / "k.pem")]
    # the CLI's own temp rule would refuse a key under pytest's tmp dir: TMPDIR, TEMP and TMP point elsewhere
    away = {"TMPDIR": str(tmp_path / "elsewhere"), "TEMP": str(tmp_path / "elsewhere"), "TMP": str(tmp_path / "elsewhere")}
    (tmp_path / "elsewhere").mkdir()
    done = _cli("sign", "--statement", str(s.statement), "--gate", str(s.gate), *common, env=away)
    assert done.returncode == 0, done.stderr
    assert "sequence 7" in done.stdout and "sha256:" in done.stdout
    pub = str(keys / "k.pub.pem")
    pin = _cli("pin", "--pub", pub)
    assert pin.returncode == 0 and pin.stdout.strip().startswith("sha256:")
    ok = _cli("verify", "--statement", str(s.out / "statement.json"), "--signature", str(s.out / "statement.sig"),
              "--pub", pub, "--pin", pin.stdout.strip())
    assert ok.returncode == 0, ok.stderr
    own = _cli("verify", "--statement", str(s.out / "statement.json"), "--signature", str(s.out / "statement.sig"), "--pub", pub)
    assert own.returncode == 0, own.stderr
    bad = _cli("verify", "--statement", str(s.out / "statement.json"), "--signature", str(s.out / "statement.sig"),
               "--pub", pub, "--pin", "sha256:" + "0" * 64)
    assert bad.returncode == 2 and "refused" in bad.stderr


def test_the_cli_refuses_without_a_gate_and_exits_2(tmp_path):
    s = Setup(tmp_path, _st())
    gate = _gate()
    gate["verdict"] = "FAIL"
    _dump(s.gate, gate)
    done = _cli("sign", "--statement", str(s.statement), "--gate", str(s.gate), "--key", str(s.key),
                "--ledger", str(s.ledger), "--out", str(s.out))
    assert done.returncode == 2 and "refused" in done.stderr and "gate" in done.stderr
    assert s.written() == [] and not s.ledger.exists()


def test_the_cli_needs_a_gate_for_a_production_statement(tmp_path):
    s = Setup(tmp_path, _st())
    done = _cli("sign", "--statement", str(s.statement), "--key", str(s.key), "--ledger", str(s.ledger), "--out", str(s.out))
    assert done.returncode == 2 and "--gate" in done.stderr


# --- a statement its readers would refuse is not signed ---------------------------------------------------------------------------

def test_a_statement_longer_than_a_reader_takes_is_outside_the_format(rel):
    t = "x" * 199
    info = {"purpose": t, "kind": "safety", "changes": [t + c for c in "abcd"], "duration_min": 600, "unavailable": [t + c for c in "abcd"],
            "instructions": [t + c for c in "abcd"], "manual": t, "function": t[:40]}
    st = _st("statement-test.json")
    st["compat"]["ota_lite_min"] = "1.2.0"
    st["information"] = info
    assert rel.statement_problems(st) == [] and len(rel.canonical(st)) <= rel.MAX_BYTES
    st["rxswin"] = [{"regulation": "R%d" % n, "code": "x" * 40} for n in range(1, 9)]
    assert len(rel.canonical(st)) > rel.MAX_BYTES
    assert [p for p in rel.statement_problems(st) if "over 4096 bytes" in p]
    with pytest.raises(rel.ReleaseRefused):
        rel.parse(rel.canonical(st), "statement")


def test_new_fields_for_the_pi5_wait_for_the_pinned_reader(tmp_path, signer):
    """The rule on a tree of its own, whose build script gives one digest: the pin of that digest, another, and none."""
    (tmp_path / "sdv" / "stack").mkdir(parents=True)
    (tmp_path / "sdv" / "cpp").mkdir()
    (tmp_path / "sdv" / "cpp" / "build_image.py").write_text("def sources_sha256(target):\n    return {'sdv-ota-pi5': 'aa'}[target]\n")
    images = tmp_path / "sdv" / "stack" / "images.json"

    def why(st, pin):
        images.write_text(json.dumps({"cppbuild": {"binaries": {"arm64": {"sdv-ota-pi5": {"sources_sha256": pin}} if pin else {}}}}))
        return signer.pi5_reader_problem(st, tmp_path)
    old = _st("statement-test.json")
    assert old["companions"] and why(old, "bb") is None                       # nothing new in it: every reader takes it
    new = dict(old, rxswin=[{"regulation": "R79", "code": ""}])
    assert why(new, "aa") is None
    assert "rebuild and pin it first" in why(new, "bb") and "rxswin" in why(new, "bb")
    assert "cannot be told" in why(new, "")
    assert "companion_gates" in why(_payload_release(), "bb") and why(_payload_release(), "aa") is None
    assert why(dict(new, companions=[]), "bb") is None                        # it never reaches the Pi 5
