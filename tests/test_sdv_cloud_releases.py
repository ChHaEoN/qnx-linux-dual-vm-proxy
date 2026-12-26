"""The OTA repositories and the release statement's push (twinctl).

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ: this file drives tests/test_sdv_cloud.py's rig and its stand-in for the CLI and
for docker (tests/twin_stub_aws.py). The fixture values are tests/test_sdv_cloud.py's, put together when the tests run, and the
fixture statement (tests/fixtures/ota/release/): documentation values only. No statement here is signed: twinctl reads a statement's
form and its sequence, and holds the image's signature byte for byte to the statement.sig beside the file, but never verifies it (the
board does), so a signature here is 64 bytes of a test's own.

What is held here, by number (each numbered test is named test_<number>_...)
  1  with TWIN_ECR=1 every step that stood before the release repositories renders as it did (the operator role's policy, ecr-repository and
     ecr-lifecycle and the pull steps among them): the two OTA steps are added, and only the calls outside the table move
  2  the two OTA steps are in the table only with TWIN_ECR=1 (or while one of them stands), right after ecr-lifecycle and before the
     pull steps, so a teardown removes them before the app's repository; with TWIN_ECR=0 and only the app's steps standing, nothing
     of them is in any output
  3  ota-repositories makes sdv-twin/releases and sdv-twin/pi5-payload: IMMUTABLE, AES256 given explicitly, the twin's tag, no
     scanning configuration and no repository policy; ota-lifecycle one rule each, the newest 10 payloads
     and the newest 10 test statements kept, a release's never expired; status reads each as rendered
  4  a repository read back otherwise (MUTABLE, KMS, a policy, another lifecycle) is said by its name; one that is there and not
     ours is refused and not touched
  5  their tag is the twin's, and the budget's one tag filter selects exactly that tag
  6  the operator role's policy does not move: its repository statement is on repository/sdv-twin/*, which holds both new
     repositories, and the pull role's too; the policy stays within IAM's 10,240 characters for a role's inline policies
  7  teardown: a repository with an image is not deleted (no --force); TWIN_ECR=0 takes effect only once no OTA step stands
  8  exit-checks: the expected repositories are exactly the app's and the two (three), each IMMUTABLE and AES256
  9  push --statement: the render (the repository sdv-twin/releases, the tag the statement's own sequence gives, rel-NNNN for a
     release and test-NNNN for a test statement, four digits at least), nothing sent before its approval; then the image proved
     to hold exactly that statement and the signature beside it and nothing else, the push and its read-back, recorded with the
     statement's sha256 and the signature's
  10 a tag is used once: refused when the state records it pushed, or records another statement or image under it, and when the
     repository holds it already; a push of the same statement and image that never ended (`sending`, `unverified`) is taken up
     again by the registry's read: sent when the tag is absent, recorded when it holds the store ID
  11 a statement file or a statement image out of its form is refused by name before anything is tagged
  12 every call of the OTA steps and of the statement's push is one `plan` lists and the operator policy lets through

Does not demonstrate: anything of the account (what ECR answers, whether the lifecycle rule or the tag filter does what is read
here), that the board finds a statement under its tag (tests/test_sdv_ota_lite_release.py holds ota-lite's side), that a statement
verifies, or any timing.
"""
import base64
import fnmatch
import gzip
import hashlib
import io
import json
import os
import shlex
import sys
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_budget as bu

TW = tc.TW
Rig = tc.Rig

RELEASES = "sdv-twin/releases"
PAYLOAD = "sdv-twin/pi5-payload"
OTA_STEPS = ["ota-repositories", "ota-lifecycle"]
ECR_STEPS = ["ecr-repository", "ecr-lifecycle"]
COST_STEPS = ["cost-alarms"] + ["alarm-test-" + k for k in tc.COST]
FIXTURES = tc.REPO / "tests" / "fixtures" / "ota" / "release"
RELEASE = json.loads((FIXTURES / "statement.canonical.json").read_bytes())       # a fixture: a release, sequence 7
TEST_STATEMENT = json.loads((FIXTURES / "statement-test.json").read_bytes())       # a fixture: a test statement, sequence 1
SIG = hashlib.sha512(b"a test's 64 bytes in a signature's place: nothing here is signed").digest()
DROP = object()


def canonical(value: Any) -> bytes:
    """release.py's canonical encoding: sorted keys, compact, ASCII."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


def statement(base: Optional[Dict[str, Any]] = None, **change: Any) -> bytes:
    v = dict(RELEASE if base is None else base)
    for k, x in change.items():
        if x is DROP:
            v.pop(k, None)
        else:
            v[k] = x
    return canonical(v)


class Link:
    """A layer's member that is a link to another name, no regular file: kind tarfile.SYMTYPE or tarfile.LNKTYPE."""

    def __init__(self, kind: bytes, target: str) -> None:
        self.kind, self.target = kind, target


Member = Tuple[str, Union[bytes, Link]]


def layer(files: List[Member]) -> bytes:
    """A layer's tar: each name a regular file of its bytes, a link when its value is a Link, or a directory entry when the name
    ends in '/'."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tf:
        for name, data in files:
            info = tarfile.TarInfo(name)
            if isinstance(data, Link):
                info.type, info.linkname = data.kind, data.target
                tf.addfile(info)
                continue
            if name.endswith("/"):
                info.type = tarfile.DIRTYPE
                tf.addfile(info)
                continue
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return out.getvalue()


def statement_image(data: bytes, sig: bytes = SIG, arch: str = "arm64", runnable: Optional[Dict[str, Any]] = None,
                    files: Optional[List[Member]] = None, layers: int = 1, more: Optional[List[List[Member]]] = None,
                    guest_os: str = "linux", gz: bool = False) -> Tuple[str, Dict[str, str]]:
    """A statement image as the docker stand-in's `save` gives it: (its store ID, its blobs in base64 by digest). Its first layer
    holds statement.json and statement.sig at the root (`files` replaces that list); `more` adds layers of the files given;
    `layers` above 1 adds layers that each hold one other file, which a statement image may not hold; `runnable` goes
    into the config's own config (a Cmd, an Entrypoint); `guest_os` is the config's os; `gz` gzips every layer, as a save from
    Docker's containerd store may carry them (each layer's mediaType then tar+gzip, the config's diff_ids still the plain tars')."""
    plain = [layer([("statement.json", data), ("statement.sig", sig)] if files is None else files)]
    plain += [layer(f) for f in more or []]
    plain += [layer([("filler-%d" % i, b"")]) for i in range(1, layers)]
    tars = [gzip.compress(tar, mtime=0) for tar in plain] if gz else plain
    lds = ["sha256:" + hashlib.sha256(tar).hexdigest() for tar in tars]
    dids = ["sha256:" + hashlib.sha256(tar).hexdigest() for tar in plain]
    config = json.dumps({"architecture": arch, "os": guest_os, "config": dict(runnable or {}),
                         "rootfs": {"type": "layers", "diff_ids": dids}}, sort_keys=True).encode()
    cfg = "sha256:" + hashlib.sha256(config).hexdigest()
    media = "application/vnd.oci.image.layer.v1.tar" + ("+gzip" if gz else "")
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cfg, "size": len(config)},
                           "layers": [{"mediaType": media, "digest": ld, "size": len(tar)}
                                      for ld, tar in zip(lds, tars)]},
                          sort_keys=True).encode()
    store = "sha256:" + hashlib.sha256(manifest).hexdigest()
    return store, {d: base64.b64encode(b).decode("ascii") for d, b in [(cfg, config), (store, manifest)] + list(zip(lds, tars))}


def put_statement(rig: Rig, data: bytes, name: str = "statement.json", sig: Optional[bytes] = SIG) -> Path:
    """The statement file, and the signature beside it as sign_release.py writes both into one directory (statement.sig; None: none)."""
    p = rig.inputs / name
    p.write_bytes(data)
    beside = rig.inputs / "statement.sig"
    if sig is None:
        beside.unlink(missing_ok=True)
    else:
        beside.write_bytes(sig)
    return p


def statement_argv(path: Path, store: str) -> List[str]:
    return ["push", "--statement", str(path), "--store-id", store, "--docker", tc.docker_prefix()]


def images(rig: Rig, repo: str) -> List[Any]:
    return list(rig.account()["repositories"][repo]["images"])


def pushes(rig: Rig) -> Dict[str, Any]:
    return dict(json.loads((rig.state / "state.json").read_text(encoding="utf-8")).get("pushes", {}))


def checks(path: Path) -> Dict[str, Any]:
    return {c["check"]: c for c in json.loads((path / "exit-checks.json").read_text(encoding="utf-8"))["checks"]}


# ================================================================================================= rigs

@pytest.fixture(scope="module")
def started(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    return Rig(tmp_path_factory.mktemp("started") / "twin").start()


@pytest.fixture
def rig(tmp_path: Path, started: Rig) -> Rig:
    return started.copy(tmp_path / "rig", logs=False)


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """TWIN_ECR=1 and the four ECR steps applied, each approved as shown: nothing of the twin's own table is made."""
    rig = tc.with_keys(Rig(tmp_path_factory.mktemp("made") / "twin").start(), pull=False)
    rig.run("plan", "--no-cli", expect=0)
    for step in ECR_STEPS + OTA_STEPS:
        rig.go("apply", step)
    return rig


@pytest.fixture
def ota(tmp_path: Path, made: Rig) -> Rig:
    return tc.with_keys(made.copy(tmp_path / "ota"), pull=False)


ROW = "ECR: the repositories are exactly the expected ones, IMMUTABLE, AES256"


# ================================================================================================= 1, 2: the table

def renders6(rig: Rig, tmp: Path, env: Dict[str, str]) -> Dict[str, str]:
    """tests/test_sdv_cloud.py's renders_of() over every step, the image transport's listings read through TW.listing_of."""
    copy = rig.copy(tmp, logs=False)
    (copy.state / "salt").write_bytes(tc.FIXED_SALT)
    (copy.inputs / "device.csr").write_bytes(b"a test's placeholder, not a signing request\n")
    base = copy.base.as_posix()

    def norm(calls: List[Any]) -> List[Any]:
        return [TW.Call(c.service, c.op, tuple(a.replace(base, "<base>") for a in c.args), c.write) for c in calls]

    saved = dict(os.environ)
    out: Dict[str, str] = {}
    try:
        for k in list(os.environ):
            if k.startswith(("TWIN_", "AWS_")):
                del os.environ[k]
        os.environ.update({k: v.replace(str(rig.base), str(copy.base)) for k, v in env.items()})
        t = TW.Twin(copy.state, None, False)
        for step in t.steps + [TW.OTHER]:
            parts = []
            for strict, mode in ((True, "apply"), (False, "teardown")):
                try:
                    rd = t.render(step, strict)
                    parts.append(TW.render_hash(t, rd, mode, norm(rd.built.creates if strict else rd.built.deletes)))
                    if not strict:
                        reads = [c for _k, c in rd.built.reads] + ([TW.listing_of(step.listing)[0]] if step.listing else [])
                        parts.append(json.dumps([c.argv() for c in norm(reads)]))
                except TW.TwinError as e:
                    parts.append("refused:" + e.name)
            out[step.id] = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:24]
    finally:
        os.environ.clear()
        os.environ.update(saved)
    return out


# What renders6() gives with TWIN_ECR=1 and the pull role's keys, on a started rig: every step that stood before the release
# repositories and the cost cuts did, and `other`, the calls outside the table.
HELD_ECR_RENDERS: Dict[str, str] = {
    "alarm-notice": "761e5d5930bab9754cb12256", "alarm-test-bytes": "2f5d0dc5cf6d61453481db07",
    "alarm-test-failure": "93e7ae2359259c7290d73ab2", "alarm-test-publish": "a2b8e6c7eb821fe1a88016c5",
    "alarm-test-records": "c26ad12baa9d98cddea65e43", "alarm-test-shadow": "ea123ebba523f6b55df1f505",
    "alarms": "be0985d920d1306dfcd7da38", "attachments": "6a545eb26a4bdfab2ed65be6", "breaker-log": "50eb8be37d3c93c17356b001",
    "breaker-role": "a0018166bcaebf311146ef9b", "bucket": "c2468954899ef2576b0f819f", "bucket-objects": "d29dbbf789c7a4024184ef16",
    "certificate": "69f5d958b0d287178e31fc70", "dry-trip": "20f1349f6f72f05e3b80d57d", "ecr-lifecycle": "3a102d5a401b50ac5aa32826",
    "ecr-repository": "98158d26f08d40325469251e", "firehose-log": "b27f58761077a8d69bd380aa", "firehose-role": "2c9cea9573f7218e566687bc",
    "function": "9ae0330fbb0ce64a7e8f8c5b", "function-concurrency": "5c23891335a46ae6c96b0cde",
    "function-policy": "fc64402f0278e78b65efad7a", "function-status": "542638ef90824ac0721e569d", "glue": "6005f8206c1392f53b3b31ba",
    "go-live-certificate": "d622ea0bf70d89506c99f298", "go-live-rule": "ca6a41e0ac33922663fad61d",
    "iot-log-group": "7c657ecb8e9fc8cb54d8573f", "iot-logging": "3ada0c1842f191f933141c45", "iot-logging-role": "f15be7e6fa3727af9ed8f862",
    "notice-topic": "f1a77942eab9f85824f72197", "operator-role": "e52afa28d46ea4fa3580a98a", "other": "f9945d81f7a3bb5d5f0e3d2b",
    "policy": "7004ab5b19a7918eec89a424", "pull-active": "0a55ab680e870c6e984ac9fb", "pull-attachment": "d4f8601bfa101b0099116004",
    "pull-certificate": "c7762caacece78401cae1152", "pull-inactive": "b50643cf24dbf060804cfc18", "pull-policy": "ac74825a332542b775f5a8a1",
    "pull-role": "13870c2e10864d3736bd4c14", "reattach-policy": "03b961fcdaf32b7dc2ee4eee", "role-alias": "ec328c8a93365a4fa7106747",
    "rule": "391250798ea08fa0c66fad3c", "rule-role": "229917c50254bed294f75b4b", "shadows": "12b38ae2867afda5da7ad58a",
    "stream": "5f2a2097042db0dce2a4fcac", "thing": "afbe91b8071a55990ed6394d", "workgroup": "d148bafc807d43dacc045878"}


def ecr_env(rig: Rig) -> Dict[str, str]:
    csr = rig.inputs / "orin.csr"
    csr.write_bytes(b"the Orin's placeholder, not a signing request\n")
    return {"TWIN_ECR": "1", "TWIN_PULL_ROLE": tc.PULL_ROLE, "TWIN_ORIN_CSR": str(csr), "TWIN_ORIN_CERTIFICATE_OUT": str(rig.inputs / "orin.crt")}


def test_1_with_twin_ecr_every_step_that_stood_before_renders_as_it_did(rig: Rig, tmp_path: Path) -> None:
    tc.with_keys(rig)
    got = renders6(rig, tmp_path / "copy", ecr_env(rig))
    assert {k: v for k, v in got.items() if k in HELD_ECR_RENDERS and v != HELD_ECR_RENDERS[k]} == {}
    assert sorted(set(got) - set(HELD_ECR_RENDERS)) == sorted(OTA_STEPS + COST_STEPS + list(TW.PULL_ALARM_STEPS))
    assert set(HELD_ECR_RENDERS) <= set(got)


def test_2_the_ota_steps_stand_only_with_twin_ecr_right_after_ecr_lifecycle_and_before_the_pull_steps(rig: Rig) -> None:
    before = tc.step_ids(rig)
    rig.extra["TWIN_ECR"] = "0"
    assert tc.step_ids(rig) == before and not [s for s in before if s.startswith("ota-")]
    rig.extra["TWIN_ECR"] = "1"
    assert tc.step_ids(rig) == before + ECR_STEPS + OTA_STEPS
    tc.with_keys(rig)
    ids = tc.step_ids(rig)
    last = ECR_STEPS + OTA_STEPS + tc.PULL_STEPS
    assert ids[-len(last):] == last
    assert tc.teardown_ids(rig)[:9] == ["pull-alarm", "pull-attachment", "pull-certificate", "pull-policy", "role-alias",
                                        "ota-lifecycle", "ota-repositories", "ecr-lifecycle", "ecr-repository"]


# ================================================================================================= 3, 4, 5: the two repositories

def test_2_plan_takes_the_clis_sample_of_the_lifecycle_calls_for_what_it_is(rig: Rig) -> None:
    """What CLI 2.35.1 says, offline, of each lifecycle call: its own sample's text is too short. No refusal of the render."""
    says = tc.HEAD + "Invalid length for parameter lifecyclePolicyText, value: 19, valid min length: 100"
    tc.with_keys(rig, pull=False)
    rig.edit(lambda a: a.update(skeleton_says={"ecr %s-lifecycle-policy" % op: says for op in ("put", "get", "delete")}))
    ran = rig.run("plan", expect=0)
    assert "0 refused by the CLI" in ran.out and "REFUSED BY THE CLI" not in ran.out and "the CLI refuses" not in ran.text


def test_3_release_statements_that_never_expire_stay_far_under_the_twins_monthly_bound() -> None:
    """What a statement's image holds is bounded: the statement, its signature, a tar's blocks and the image's two JSON files,
    at most 32 KiB together. A release a day for ten years, at the provider's list price a GB-month for a private repository
    (a design input, 0.10 USD), costs a hundredth of the twin's bound of 10 USD a month at most."""
    most = 32 * 1024
    assert TW.STATEMENT_MAX_BYTES + TW.SIGNATURE_BYTES + 10240 < most
    assert 10 * 366 * most / 1e9 * 0.10 <= 10.0 / 100


def test_3_the_two_repositories_are_immutable_aes256_tagged_have_no_policy_and_keep_ten(rig: Rig) -> None:
    tc.with_keys(rig, pull=False)
    rig.run("plan", "--no-cli", expect=0)
    plan = {s["id"]: s for s in rig.plan()}
    docs = rig.render / "ota-repositories"
    assert plan["ota-repositories"]["creates"] == [
        ["ecr", "create-repository", "--repository-name", repo, "--image-tag-mutability", "IMMUTABLE", "--encryption-configuration",
         "file://" + (docs / "repository-encryption.json").as_posix(), "--tags", "file://" + (docs / "repository-tags.json").as_posix()]
        for repo in (RELEASES, PAYLOAD)]
    assert plan["ota-repositories"]["deletes"] == [["ecr", "delete-repository", "--repository-name", repo] for repo in (RELEASES, PAYLOAD)]
    assert rig.doc("ota-repositories", "repository-encryption") == {"encryptionType": "AES256"}
    assert rig.doc("ota-repositories", "repository-tags") == [{"Key": "dualvm-twin", "Value": tc.PREFIX}]
    assert rig.doc("ota-lifecycle", "repository-lifecycle") == {"rules": [{
        "rulePriority": 1, "description": "keep the newest 10 images of the repository", "action": {"type": "expire"},
        "selection": {"tagStatus": "any", "countType": "imageCountMoreThan", "countNumber": 10}}]}
    # the statements' own: no rule names rel-, so a release's statement stays for a board that was off
    assert rig.doc("ota-lifecycle", "releases-lifecycle") == {"rules": [{
        "rulePriority": 1, "description": "keep the newest 10 test statements; a release statement never expires", "action": {"type": "expire"},
        "selection": {"tagStatus": "tagged", "tagPrefixList": ["test-"], "countType": "imageCountMoreThan", "countNumber": 10}}]}
    assert plan["ota-lifecycle"]["creates"] == [
        ["ecr", "put-lifecycle-policy", "--repository-name", repo, "--lifecycle-policy-text",
         "file://" + (rig.render / "ota-lifecycle" / doc).as_posix()]
        for repo, doc in ((RELEASES, "releases-lifecycle.json"), (PAYLOAD, "repository-lifecycle.json"))]
    text = json.dumps(tc.every_call(rig))
    assert "set-repository-policy" not in text and "put-registry-policy" not in text and "image-scanning" not in text
    assert "MUTABLE\"" not in text.replace("IMMUTABLE\"", "")
    assert TW.ECR_OTA == ("releases", "pi5-payload") and TW.RELEASES_REPOSITORY == RELEASES and TW.LIFECYCLE_KEEP == 10
    assert "refused: step-needs:" in rig.go("apply", "ota-lifecycle", expect=1).err
    rig.go("apply", "ota-repositories")
    rig.go("apply", "ota-lifecycle")
    for repo in (RELEASES, PAYLOAD):
        r = rig.account()["repositories"][repo]
        assert (r["mutability"], r["encryption"], r["policy"], r["tags"]) == ("IMMUTABLE", {"encryptionType": "AES256"}, None, True)
        assert json.loads(r["lifecycle"]) == rig.doc("ota-lifecycle", "releases-lifecycle" if repo == RELEASES else "repository-lifecycle")
    assert tc.REPOSITORY not in rig.account()["repositories"]                          # the app's repository is its own step's
    lines = {line.split()[0]: line for line in rig.run("status", expect=0).out.split("\n") if line.startswith("  ")}
    assert "as rendered" in lines["ota-repositories"] and "as rendered" in lines["ota-lifecycle"]
    assert "not found" in lines["ecr-repository"]
    assert not tc.clean6("".join(x.text for x in rig.said))


@pytest.mark.parametrize("repo", [RELEASES, PAYLOAD])
@pytest.mark.parametrize("change,said", [
    (lambda r: r.update(mutability="MUTABLE"), "%s: its tags are not IMMUTABLE"),
    (lambda r: r.update(encryption={"encryptionType": "KMS"}), "%s: its encryption is not AES256"),
    (lambda r: r.update(policy=json.dumps({"Version": TW.V, "Statement": []})), "%s has a repository policy"),
], ids=["mutable", "kms", "policy"])
def test_4_a_repository_read_back_otherwise_than_rendered_says_why(ota: Rig, repo: str, change: Any, said: str) -> None:
    ota.edit(lambda a: change(a["repositories"][repo]))
    lines = {x.split()[0]: x for x in ota.run("status").out.split("\n") if x.startswith("  ")}
    assert "DIFFERS: " + said % repo in lines["ota-repositories"] and "as rendered" in lines["ecr-repository"]


@pytest.mark.parametrize("repo", [RELEASES, PAYLOAD])
def test_4_a_lifecycle_read_back_otherwise_and_a_missing_one_are_said(ota: Rig, repo: str) -> None:
    other = json.loads(ota.account()["repositories"][repo]["lifecycle"])
    other["rules"][0]["selection"]["countNumber"] = 1000
    ota.edit(lambda a: a["repositories"][repo].update(lifecycle=json.dumps(other)))
    line = [x for x in ota.run("status").out.split("\n") if x.split()[:1] == ["ota-lifecycle"]][0]
    assert "DIFFERS: %s: its lifecycle policy is not the render" % repo in line
    ota.edit(lambda a: a["repositories"][repo].update(lifecycle=None))
    line = [x for x in ota.run("status").out.split("\n") if x.split()[:1] == ["ota-lifecycle"]][0]
    assert "DIFFERS: %s has no lifecycle policy" % repo in line


def test_4_a_releases_repository_that_is_there_and_not_ours_is_refused_and_not_touched(rig: Rig) -> None:
    tc.with_keys(rig, pull=False)
    rig.edit(lambda a: a.update(repositories={RELEASES: {"mutability": "MUTABLE", "encryption": {"encryptionType": "AES256"},
                                                         "policy": None, "lifecycle": None, "images": [], "tags": False}}))
    digest = rig.shown("apply", "ota-repositories")
    ran = rig.run("apply", "ota-repositories", "--approve", "ota-repositories:" + digest, expect=1)
    assert "refused: exists-not-ours:" in ran.err and rig.writes() == []
    assert rig.account()["repositories"][RELEASES]["mutability"] == "MUTABLE" and PAYLOAD not in rig.account()["repositories"]


def test_5_the_two_repositories_carry_the_twins_tag_which_the_budgets_one_tag_filter_selects(rig: Rig) -> None:
    tc.with_keys(bu.e3(rig), pull=False)
    rig.run("plan", "--no-cli", expect=0)
    budget = rig.doc("budget", "budget")
    tags = rig.doc("ota-repositories", "repository-tags")
    assert ["user:%s$%s" % (t["Key"], t["Value"]) for t in tags] == budget["CostFilters"]["TagKeyValue"]
    assert tags == rig.doc("ecr-repository", "repository-tags")
    assert [c[c.index("--tags") + 1] for s in rig.plan() if s["id"] == "ota-repositories" for c in s["creates"]] == [
        "file://" + (rig.render / "ota-repositories" / "repository-tags.json").as_posix()] * 2


# ================================================================================================= 6: the operator policy

def test_6_the_operator_policy_does_not_move_and_its_repository_statements_hold_the_two_within_the_inline_limit(rig: Rig,
                                                                                                                 tmp_path: Path) -> None:
    tc.with_keys(rig)
    doc = tc.operator_doc(rig)
    assert renders6(rig, tmp_path / "copy", ecr_env(rig))["operator-role"] == HELD_ECR_RENDERS["operator-role"]
    ecr, = [s for s in doc["Statement"] if s["Sid"] == "Ecr"]
    for repo in (RELEASES, PAYLOAD):
        arn = "arn:aws:ecr:%s:%s:repository/%s" % (tc.REGION, tc.ACCOUNT, repo)
        assert fnmatch.fnmatchcase(arn, ecr["Resource"]), repo
        pull, = [s for s in rig.doc("pull-role", "pull-role-policy")["Statement"] if s["Sid"] == "PullFromTheTwinsRepositories"]
        assert fnmatch.fnmatchcase(arn, pull["Resource"]), repo
    assert "releases" not in json.dumps(doc) and "pi5-payload" not in json.dumps(doc)
    assert len(json.dumps(doc, separators=(",", ":"))) <= 10240


# ================================================================================================= 7: teardown and the key

def test_7_a_repository_with_an_image_is_not_deleted_and_the_ota_steps_go_before_the_apps(ota: Rig) -> None:
    assert "refused: teardown-order:" in ota.run("teardown", "ecr-lifecycle", expect=1).err       # the OTA steps stand after it
    assert "refused: teardown-order:" in ota.run("teardown", "ota-repositories", expect=1).err    # its lifecycle stands
    ota.go("teardown", "ota-lifecycle")
    ota.edit(lambda a: a["repositories"][RELEASES]["images"].append({"imageDigest": "sha256:" + "a" * 64, "imageTags": ["rel-0007"]}))
    digest = ota.shown("teardown", "ota-repositories")
    ran = ota.run("teardown", "ota-repositories", "--approve", "ota-repositories:" + digest, expect=1)
    assert "refused: precondition: the repository sdv-twin/releases holds 1 image(s)" in ran.err
    assert {RELEASES, PAYLOAD} <= set(ota.account()["repositories"])
    ota.edit(lambda a: a["repositories"][RELEASES]["images"].clear())
    ota.go("teardown", "ota-repositories")
    deletes = [c for c in ota.writes() if c[1].startswith("delete-")]
    assert all("--force" not in c for c in deletes) and set(ota.account()["repositories"]) == {tc.REPOSITORY}
    for step in ("ecr-lifecycle", "ecr-repository"):
        ota.go("teardown", step)
    assert "verify-gone: gone" in ota.run("verify-gone", expect=0).out
    assert not tc.clean6("".join(x.text for x in ota.said))


def test_7_twin_ecr_0_takes_effect_only_once_no_ota_step_stands(rig: Rig) -> None:
    tc.with_keys(rig, pull=False)
    rig.go("apply", "ota-repositories")
    rig.extra["TWIN_ECR"] = "0"
    ran = rig.run("plan", "--no-cli", expect=0)
    assert "0 gap(s) in the operator role's policy" in ran.out
    assert [s["id"] for s in rig.plan()][-4:] == ECR_STEPS + OTA_STEPS
    assert "Ecr" in {s["Sid"] for s in rig.doc("operator-role", "operator-role-policy")["Statement"]}
    rig.go("teardown", "ota-repositories")
    rig.run("plan", "--no-cli", expect=0)
    assert not [s for s in rig.plan() if s["id"] in ECR_STEPS + OTA_STEPS]


def test_7_with_twin_ecr_0_and_only_the_apps_steps_standing_nothing_of_ota3_is_in_any_output(rig: Rig, tmp_path: Path) -> None:
    """the live twin's likely state (the app's repository and its lifecycle made, the key 0) gives the base's outputs: no
    OTA step in the table, `status` or the teardown's list, no read of the two repositories in `plan`, and the exit expects the
    app's repository alone. With the key 1 the two steps join, and the exit expects three."""
    tc.with_keys(rig, pull=False)
    rig.go("apply", "ecr-repository")
    rig.go("apply", "ecr-lifecycle")
    rig.extra["TWIN_ECR"] = "0"
    ran = rig.run("plan", "--no-cli", expect=0)
    assert [s["id"] for s in rig.plan()][-2:] == ECR_STEPS and not [s for s in rig.plan() if s["id"] in OTA_STEPS], ran.out
    calls = json.dumps(tc.every_call(rig))
    assert RELEASES not in calls and PAYLOAD not in calls and "ota-" not in ran.out
    assert "ota-" not in rig.run("status", expect=0).out and "ota-" not in rig.run("teardown", expect=0).out
    rig.run("exit-checks", "--capture", tmp_path / "zero", expect=1)
    row = checks(tmp_path / "zero")[ROW]
    assert row["result"] == "pass" and row["shape"] == {"expected": 1, "listed": 1, "immutable": 1, "aes256": 1}
    rig.extra["TWIN_ECR"] = "1"
    rig.run("plan", "--no-cli", expect=0)
    assert [s["id"] for s in rig.plan()][-2:] == OTA_STEPS
    rig.run("exit-checks", "--capture", tmp_path / "one", expect=1)
    assert checks(tmp_path / "one")[ROW]["shape"] == {"expected": 3, "listed": 1, "immutable": 1, "aes256": 1}
    assert not tc.clean6("".join(x.text for x in rig.said))


# ================================================================================================= 8: exit-checks


def test_8_the_exit_expects_the_apps_repository_and_the_two(ota: Rig, tmp_path: Path) -> None:
    ota.run("exit-checks", "--capture", tmp_path / "all", expect=1)                # the twin's own checks fail on a twin not made
    row = checks(tmp_path / "all")[ROW]
    assert row["result"] == "pass" and row["shape"] == {"expected": 3, "listed": 3, "immutable": 3, "aes256": 3}
    assert checks(tmp_path / "all")["ECR: no repository policy on a sdv-twin/ repository"]["shape"]["repositories"] == 3


@pytest.mark.parametrize("change", [
    lambda a: a["repositories"].pop(PAYLOAD),
    lambda a: a["repositories"][RELEASES].update(mutability="MUTABLE"),
    lambda a: a["repositories"][PAYLOAD].update(encryption={"encryptionType": "KMS"}),
    lambda a: a["repositories"].update({"sdv-twin/another": dict(a["repositories"][RELEASES], images=[])}),
], ids=["payload-gone", "releases-mutable", "payload-kms", "another"])
def test_8_the_exit_fails_on_a_missing_mutable_kms_or_extra_repository(ota: Rig, tmp_path: Path, change: Any) -> None:
    ota.edit(change)
    ran = ota.run("exit-checks", "--capture", tmp_path / "capture", expect=1)
    assert checks(tmp_path / "capture")[ROW]["result"] == "FAIL" and not tc.clean6(ran.text)


def test_8_with_the_apps_repository_alone_the_exit_says_two_are_missing(rig: Rig, tmp_path: Path) -> None:
    tc.with_keys(rig, pull=False)
    rig.go("apply", "ecr-repository")
    rig.run("exit-checks", "--capture", tmp_path / "capture", expect=1)
    row = checks(tmp_path / "capture")[ROW]
    assert row["result"] == "FAIL" and row["shape"] == {"expected": 3, "listed": 1, "immutable": 1, "aes256": 1}


# ================================================================================================= 9: push --statement

def test_9_the_statements_push_prints_its_render_and_sends_nothing_without_the_approval_or_before_the_repository(rig: Rig) -> None:
    data = statement()
    store, blobs = statement_image(data)
    tc.with_keys(rig, pull=False)
    rig.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(rig, data)
    ran = rig.run(*statement_argv(path, store), expect=1)
    assert "refused: push-needs-repository:" in ran.err and "ota-repositories" in ran.err and rig.log() == []
    rig.go("apply", "ecr-repository")
    assert "refused: push-needs-repository:" in rig.run(*statement_argv(path, store), expect=1).err   # the app's is not the releases'
    rig.go("apply", "ota-repositories")
    since = len(rig.log())
    ran = rig.run(*statement_argv(path, store), expect=3)
    assert rig.log()[since:] == [] and tc.docker_log(rig) == []
    for line in ("  repository: sdv-twin/releases", "  tag: rel-0007", "  kind: release", "  sequence: 7", "  app: hard-brake-hazard",
                 "  image_id: " + RELEASE["image_id"], "  statement sha256: " + hashlib.sha256(data).hexdigest(),
                 "  signature sha256: " + hashlib.sha256(SIG).hexdigest(), "  store ID: " + store,
                 "  aws ecr get-login-password",
                 "  aws ecr describe-images --repository-name sdv-twin/releases --image-ids imageTag=rel-0007"):
        assert line in ran.out.split("\n"), line
    digest = tc.printed_hash(ran)
    assert "--approve push:" + digest in ran.out and tc.REGISTRY not in ran.text and not tc.clean6(ran.text)
    # the hash covers the statement's bytes: another statement of the same sequence is another render
    other = put_statement(rig, statement(version="2.0.1"), "other.json")
    ran = rig.run(*statement_argv(other, store) + ["--approve", "push:" + digest], expect=1)
    assert "refused: approval-for-another-render:" in ran.err and rig.log()[since:] == [] and tc.docker_log(rig) == []
    # and the store ID's: an approval printed for one store ID is no approval for another
    store_b, blobs_b = statement_image(data, sig=hashlib.sha512(b"a second image").digest())
    assert store_b != store
    rig.edit(lambda a: a["docker_images"].update({store_b: blobs_b}))
    path = put_statement(rig, data)
    ran = rig.run(*statement_argv(path, store_b) + ["--approve", "push:" + digest], expect=1)
    assert "refused: approval-for-another-render:" in ran.err and rig.log()[since:] == [] and tc.docker_log(rig) == []
    # and the signature's: the same statement with another signature beside it is another render
    path = put_statement(rig, data, sig=hashlib.sha512(b"another signature").digest())
    ran = rig.run(*statement_argv(path, store) + ["--approve", "push:" + digest], expect=1)
    assert "refused: approval-for-another-render:" in ran.err and rig.log()[since:] == [] and tc.docker_log(rig) == []


def test_9_a_statements_push_after_ota_repositories_was_torn_down_is_refused_and_calls_nothing(ota: Rig) -> None:
    """Torn down, the step is recorded deleted, not absent: the push still needs the releases repository made."""
    for step in ("ota-lifecycle", "ota-repositories"):
        ota.go("teardown", step)
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    since = len(ota.log())
    ran = ota.run(*statement_argv(put_statement(ota, data), store), expect=1)
    assert "refused: push-needs-repository:" in ran.err and "ota-repositories" in ran.err and "render sha256" not in ran.out
    assert ota.log()[since:] == [] and tc.docker_log(ota) == []


@pytest.mark.parametrize("change,tag", [
    (dict(sequence=1), "rel-0001"), (dict(sequence=7), "rel-0007"), (dict(sequence=9999), "rel-9999"), (dict(sequence=12345), "rel-12345"),
    (dict(sequence=2 ** 53 - 1), "rel-9007199254740991"), (dict(test=True, sequence=3), "test-0003")])
def test_9_the_tag_is_the_statements_own_sequence_four_digits_at_least_and_a_test_statement_has_its_own_prefix(
        ota: Rig, change: Dict[str, Any], tag: str) -> None:
    data = statement(**change)
    store, _blobs = statement_image(data)
    ran = ota.run(*statement_argv(put_statement(ota, data), store), expect=3)
    assert "  tag: %s" % tag in ran.out.split("\n") and "  kind: %s" % ("test" if change.get("test") else "release") in ran.out.split("\n")


def test_9_the_test_fixtures_statement_is_a_test_statements_tag() -> None:
    assert TW.statement_tag(TEST_STATEMENT) == "test-0001" and TW.statement_tag(RELEASE) == "rel-0007"


def test_9_the_statements_push_proves_the_image_pushes_reads_back_and_records_it(ota: Rig, tmp_path: Path) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    digest = tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))
    since = len(ota.log())
    ran = ota.run(*statement_argv(path, store) + ["--approve", "push:" + digest], expect=0)
    ref = tc.REGISTRY + "/" + RELEASES + ":rel-0007"
    logged = tc.docker_log(ota)
    assert [a[:1] if a[0] != "--config" else ["--config"] + a[2:3] for a in logged] == [["save"], ["image"], ["tag"], ["--config", "login"],
                                                                                        ["--config", "push"], ["rmi"]]
    assert logged[2] == ["tag", store, ref] and logged[4][2:] == ["push", ref] and logged[5] == ["rmi", ref]
    assert ["ecr", "get-login-password"] in [e["argv"][:2] for e in ota.log()[since:]]
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}] and images(ota, PAYLOAD) == []
    assert images(ota, tc.REPOSITORY) == [] and ota.account()["docker_tags"] == {}
    record = pushes(ota)[RELEASES + ":rel-0007"]
    cfg = json.loads(base64.b64decode(blobs[store]))["config"]["digest"]
    assert {k: v for k, v in record.items() if k != "at"} == {"tag": "rel-0007", "store_id": store, "config_digest": cfg,
                                                             "statement_sha256": hashlib.sha256(data).hexdigest(),
                                                             "signature_sha256": hashlib.sha256(SIG).hexdigest(),
                                                             "manifest_digest": store, "status": "pushed"}
    assert "push: sdv-twin/releases:rel-0007 pushed; the registry's manifest digest is the store ID; recorded." in ran.out
    assert tc.REGISTRY not in ran.text and not tc.clean6(ran.text)


def test_9_the_apps_push_is_as_it_was_and_takes_no_statement(ota: Rig) -> None:
    store, cfg, blobs = tc.stub_image()
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    digest = tc.printed_hash(ota.run(*tc.push_argv(store, cfg), expect=3))
    ota.run(*tc.push_argv(store, cfg) + ["--approve", "push:" + digest], expect=0)
    assert images(ota, tc.REPOSITORY) == [{"imageDigest": store, "imageTags": ["1.1.0-arm64"]}] and images(ota, RELEASES) == []
    assert "statement_sha256" not in pushes(ota)[tc.REPOSITORY + ":1.1.0-arm64"]


@pytest.mark.parametrize("argv", [
    ["--app", "hard-brake-hazard"], ["--version", "1.0.0"], ["--arch", "arm64"], ["--config-digest", "sha256:" + "a" * 64]],
    ids=["app", "version", "arch", "config-digest"])
def test_9_a_statements_push_with_an_apps_argument_is_refused(ota: Rig, argv: List[str]) -> None:
    data = statement()
    store, _blobs = statement_image(data)
    since = len(ota.log())
    ran = ota.run(*statement_argv(put_statement(ota, data), store) + argv, expect=1)
    assert "refused: push-form:" in ran.err and ota.log()[since:] == [] and tc.docker_log(ota) == []


@pytest.mark.parametrize("drop", ["--app", "--version", "--arch", "--config-digest"])
def test_9_an_apps_push_without_one_of_its_four_arguments_is_refused(ota: Rig, drop: str) -> None:
    store, cfg, _blobs = tc.stub_image()
    argv = tc.push_argv(store, cfg)
    at = argv.index(drop)
    ran = ota.run(*argv[:at] + argv[at + 2:], expect=1)
    assert "refused: push-form:" in ran.err and tc.docker_log(ota) == []


def test_9_the_sequence_and_the_tag_are_never_typed() -> None:
    options = {o for a in TW.parser()._subparsers._group_actions[0].choices["push"]._actions for o in a.option_strings}   # type: ignore
    assert "--statement" in options and not [o for o in options if "sequence" in o or "tag" in o]


# ================================================================================================= 10: a tag is used once

def on_record(rig: Rig, status: str, store: str, data: bytes, **change: Any) -> None:
    """A push of the statement DATA as the image STORE under rel-0007 on record in STATUS, as cmd_push_statement writes one; `change`
    sets a field of it (DROP removes one)."""
    record = {"tag": "rel-0007", "store_id": store, "config_digest": "sha256:" + "d" * 64,
              "statement_sha256": hashlib.sha256(data).hexdigest(), "signature_sha256": hashlib.sha256(SIG).hexdigest(),
              "status": status, "at": "2026-12-10T00:00:00Z"}
    for k, x in change.items():
        if x is DROP:
            record.pop(k, None)
        else:
            record[k] = x
    p = rig.state / "state.json"
    s = json.loads(p.read_text(encoding="utf-8"))
    s["pushes"] = {RELEASES + ":rel-0007": record}
    p.write_text(json.dumps(s, indent=1), encoding="utf-8")


@pytest.mark.parametrize("status,change", [
    ("pushed", {}),
    ("sending", {"statement_sha256": "0" * 64}), ("unverified", {"statement_sha256": "0" * 64}),
    ("sending", {"store_id": "sha256:" + "c" * 64}), ("unverified", {"store_id": "sha256:" + "c" * 64}),
    ("sending", {"signature_sha256": "0" * 64}), ("unverified", {"statement_sha256": DROP}),
], ids=["pushed", "sending-another-statement", "unverified-another-statement", "sending-another-image", "unverified-another-image",
        "sending-another-signature", "unverified-no-statement-sha256"])
def test_10_a_tag_the_state_records_pushed_or_for_another_statement_or_image_is_refused_before_its_render(
        ota: Rig, status: str, change: Dict[str, Any]) -> None:
    data = statement()
    store, _blobs = statement_image(data)
    on_record(ota, status, store, data, **change)
    since = len(ota.log())
    ran = ota.run(*statement_argv(put_statement(ota, data), store), expect=1)
    assert "refused: statement-tag-used:" in ran.err and "render sha256" not in ran.out
    assert ota.log()[since:] == [] and tc.docker_log(ota) == []
    # a newer statement takes the next sequence; a rollback is such a statement naming the older image
    newer = statement(sequence=8, image_id="sha256:" + "9" * 64)
    assert "  tag: rel-0008" in ota.run(*statement_argv(put_statement(ota, newer, "newer.json"), store), expect=3).out.split("\n")


@pytest.mark.parametrize("status", ["sending", "unverified"])
def test_10_a_push_of_the_same_statement_that_never_ended_is_sent_again_when_the_registry_lacks_the_tag(ota: Rig, status: str) -> None:
    """a push that ended `sending` or `unverified` with nothing under the tag is no use of the tag; the same signed
    bytes in the same image go again, under a new approval, and the record ends `pushed`."""
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    fresh = tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))
    on_record(ota, status, store, data)
    # the render taken up again is another render: an approval printed before the push went on record is not its approval
    assert "refused: approval-for-another-render:" in ota.run(*statement_argv(path, store) + ["--approve", "push:" + fresh], expect=1).err
    ran = ota.run(*statement_argv(path, store), expect=3)
    assert "  tag: rel-0007" in ran.out.split("\n") and "  on record: a push of this statement and image that ended `%s`" % status in ran.out
    assert tc.docker_log(ota) == []
    ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ran)], expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]
    assert [a for a in tc.docker_log(ota) if "push" in a] and pushes(ota)[RELEASES + ":rel-0007"]["status"] == "pushed"


@pytest.mark.parametrize("status", ["sending", "unverified"])
def test_10_a_push_that_never_ended_whose_image_stands_under_the_tag_is_recorded_and_nothing_is_sent(ota: Rig, status: str) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: (a.update(docker_images={store: blobs}),
                        a["repositories"][RELEASES]["images"].append({"imageDigest": store, "imageTags": ["rel-0007"]})))
    on_record(ota, status, store, data)
    path = put_statement(ota, data)
    ran = ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store),
                                                                                                expect=3))], expect=0)
    assert "stands under the tag already" in ran.out and tc.docker_log(ota) == []
    record = pushes(ota)[RELEASES + ":rel-0007"]
    assert (record["status"], record["manifest_digest"]) == ("pushed", store) and len(images(ota, RELEASES)) == 1


@pytest.mark.parametrize("status", ["sending", "unverified"])
def test_10_a_push_that_never_ended_whose_tag_holds_another_image_is_refused(ota: Rig, status: str) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: (a.update(docker_images={store: blobs}),
                        a["repositories"][RELEASES]["images"].append({"imageDigest": "sha256:" + "e" * 64, "imageTags": ["rel-0007"]})))
    on_record(ota, status, store, data)
    path = put_statement(ota, data)
    ran = ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store),
                                                                                                expect=3))], expect=1)
    assert "refused: statement-tag-taken:" in ran.err and tc.docker_log(ota) == []
    assert pushes(ota)[RELEASES + ":rel-0007"]["status"] == status


FAILING_PUSH = """import subprocess, sys
argv = sys.argv[2:]
if "push" in argv:
    sys.stderr.write("a test's docker whose push fails\\n")
    sys.exit(1)
sys.exit(subprocess.call([sys.executable, sys.argv[1], "--docker"] + argv))
"""


def test_10_a_statement_whose_docker_push_failed_goes_again_once_docker_works(ota: Rig, tmp_path: Path) -> None:
    """The counterexample: the push fails, nothing stands under the tag, and the same statement then goes."""
    wrapper = tmp_path / "failing_docker.py"
    wrapper.write_text(FAILING_PUSH, encoding="utf-8")
    failing = " ".join(shlex.quote(x) for x in (Path(sys.executable).as_posix(), wrapper.as_posix(), tc.STUB.as_posix()))
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    argv = ["push", "--statement", str(path), "--store-id", store, "--docker", failing]
    ran = ota.run(*argv + ["--approve", "push:" + tc.printed_hash(ota.run(*argv, expect=3))], expect=1)
    assert "refused: docker-failed:" in ran.err and images(ota, RELEASES) == []
    assert pushes(ota)[RELEASES + ":rel-0007"]["status"] == "sending"
    ran = ota.run(*statement_argv(path, store), expect=3)
    ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ran)], expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]
    assert pushes(ota)[RELEASES + ":rel-0007"]["status"] == "pushed"


def test_10_a_tag_the_repository_holds_is_refused_after_one_read_with_nothing_tagged_and_the_approval_kept(ota: Rig) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: (a.update(docker_images={store: blobs}),
                        a["repositories"][RELEASES]["images"].append({"imageDigest": "sha256:" + "e" * 64, "imageTags": ["rel-0007"]})))
    path = put_statement(ota, data)
    approved = statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))]
    for _ in range(2):
        since = len(ota.log())
        ran = ota.run(*approved, expect=1)
        assert "refused: statement-tag-taken:" in ran.err and "approval-spent" not in ran.err
        assert [e["argv"][:2] for e in ota.log()[since:]] == [["sts", "get-caller-identity"], ["ecr", "describe-images"]]
    assert tc.docker_log(ota) == [] and pushes(ota) == {} and len(images(ota, RELEASES)) == 1
    ota.edit(lambda a: a["repositories"][RELEASES]["images"].clear())                  # the tag is free again: the same approval goes
    ota.run(*approved, expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]


# ================================================================================================= 11: refusals of the form

@pytest.mark.parametrize("data,refusal", [
    (b"not json", "statement-invalid"),
    (b'{"sequence":7,"sequence":8}', "statement-invalid"),
    (json.dumps(RELEASE, indent=1).encode(), "statement-invalid"),                        # not the canonical encoding
    (b"[7]", "statement-invalid"),
    (statement(sequence=0), "statement-invalid"),
    (statement(sequence=-1), "statement-invalid"),
    (statement(sequence=2 ** 53), "statement-invalid"),
    (statement(sequence=True), "statement-invalid"),
    (statement(sequence="7"), "statement-invalid"),
    (statement(sequence=DROP), "statement-invalid"),
    (canonical(dict(RELEASE, sequence=7.0)), "statement-invalid"),
    (statement(test=False), "statement-invalid"),
    (statement(statement="sdv-ota-release/2"), "statement-invalid"),
    (statement(image_id="sha256:" + "A" * 64), "statement-invalid"),
    (statement(app="Hard_Brake"), "statement-invalid"),
    (statement(app="another-app"), "statement-invalid"),                                  # in its form, and no repository of the twin's
    (statement(arch="amd64"), "statement-invalid"),
    (canonical(dict(RELEASE, pad="x" * 4096)), "statement-invalid"),
    (b"\xe9", "statement-invalid"),
], ids=["not-json", "duplicate", "not-canonical", "not-an-object", "zero", "negative", "over-2^53-1", "bool", "string", "missing",
        "float", "test-false", "another-format", "image-id-form", "app-form", "app-without-repository", "arch", "over-4096", "not-utf8"])
def test_11_a_statement_out_of_its_form_is_refused_before_anything_is_sent(ota: Rig, data: bytes, refusal: str) -> None:
    since = len(ota.log())
    ran = ota.run(*statement_argv(put_statement(ota, data), "sha256:" + "f" * 64), expect=1)
    assert "refused: %s:" % refusal in ran.err and "render sha256" not in ran.out and ota.log()[since:] == [] and tc.docker_log(ota) == []
    assert "x" * 64 not in ran.text


@pytest.mark.parametrize("over", [0, 1], ids=["exactly-4096", "4097"])
def test_11_a_statement_of_exactly_4096_bytes_is_read_and_one_byte_more_is_refused(ota: Rig, over: int) -> None:
    """STATEMENT_MAX_BYTES is the largest statement taken (release.py's MAX_BYTES), not the first refused."""
    data = statement(pad="x" * (4096 + over - len(statement(pad=""))))
    assert len(data) == 4096 + over == TW.STATEMENT_MAX_BYTES + over
    ran = ota.run(*statement_argv(put_statement(ota, data), "sha256:" + "f" * 64), expect=3 if over == 0 else 1)
    if over == 0:
        assert "render sha256" in ran.out and "refused" not in ran.err, ran.err
    else:
        assert "refused: statement-invalid:" in ran.err and "over 4096 bytes" in ran.err and "render sha256" not in ran.out
    assert tc.docker_log(ota) == []


@pytest.mark.parametrize("make", ["missing", "directory", "device"])
def test_11_a_statement_path_that_is_no_regular_file_is_refused(ota: Rig, make: str) -> None:
    path = Path(os.devnull) if make == "device" else ota.inputs / "nothing-here.json"     # a device opens and reads as empty
    if make == "directory":
        path.mkdir()
    since = len(ota.log())
    ran = ota.run(*statement_argv(path, "sha256:" + "f" * 64), expect=1)
    assert "refused: statement-unreadable:" in ran.err and ota.log()[since:] == [] and tc.docker_log(ota) == []


def test_11_a_store_id_out_of_its_form_is_refused(ota: Rig) -> None:
    ran = ota.run(*statement_argv(put_statement(ota, statement()), "sha256:" + "F" * 64), expect=1)
    assert "refused: push-digest-invalid:" in ran.err and tc.docker_log(ota) == []


def two_statements(data: bytes) -> Tuple[str, Dict[str, str]]:
    return statement_image(data, files=[("statement.json", data), ("./statement.json", data), ("statement.sig", SIG)])


IMAGE_CASES: List[Any] = [
    ("differs", lambda data: statement_image(statement(version="9.9.9")), "statement-differs"),
    ("no-sig", lambda data: statement_image(data, files=[("statement.json", data)]), "statement-image-unreadable"),
    ("no-statement", lambda data: statement_image(data, files=[("statement.sig", SIG)]), "statement-image-unreadable"),
    ("two-statements", two_statements, "statement-image-unreadable"),
    ("short-sig", lambda data: statement_image(data, sig=SIG[:63]), "statement-image-unreadable"),
    ("long-sig", lambda data: statement_image(data, sig=SIG + b"\0"), "statement-image-unreadable"),
    ("in-a-directory", lambda data: statement_image(data, files=[("etc/statement.json", data), ("statement.sig", SIG)]),
     "statement-image-unreadable"),
    ("five-layers", lambda data: statement_image(data, more=[[]] * 4), "statement-image-unreadable"),
    ("cmd", lambda data: statement_image(data, runnable={"Cmd": ["/bin/sh"]}), "statement-image-runnable"),
    ("entrypoint", lambda data: statement_image(data, runnable={"Entrypoint": ["/x"]}), "statement-image-runnable"),
    ("amd64", lambda data: statement_image(data, arch="amd64"), "image-not-the-arch"),
    ("windows", lambda data: statement_image(data, guest_os="windows"), "image-not-the-arch"),
    # nothing but the two files (a key, a docker config or a filler beside them would be pushed into ECR)
    ("third-file", lambda data: statement_image(data, files=[("statement.json", data), ("statement.sig", SIG),
                                                             ("release-key.pem", b"a test's placeholder in a key's place")]),
     "statement-image-unreadable"),
    ("docker-config", lambda data: statement_image(data, files=[("statement.json", data), ("statement.sig", SIG),
                                                                ("home/owner/.docker/config.json", b"{}")]),
     "statement-image-unreadable"),
    ("filler-layer", lambda data: statement_image(data, layers=2), "statement-image-unreadable"),
    ("a-directory", lambda data: statement_image(data, files=[("etc/", b""), ("statement.json", data), ("statement.sig", SIG)]),
     "statement-image-unreadable"),
    # statement.json a link to the signature beside it, no regular file
    ("statement-symlink", lambda data: statement_image(data, files=[("statement.sig", SIG),
                                                                    ("statement.json", Link(tarfile.SYMTYPE, "statement.sig"))]),
     "statement-image-unreadable"),
    ("statement-hardlink", lambda data: statement_image(data, files=[("statement.sig", SIG),
                                                                     ("statement.json", Link(tarfile.LNKTYPE, "statement.sig"))]),
     "statement-image-unreadable"),
    # the image's signature is the one beside the statement file, byte for byte
    ("another-signature", lambda data: statement_image(data, sig=hashlib.sha512(b"another statement's signature").digest()),
     "statement-differs"),
]


@pytest.mark.parametrize("case,make,refusal", IMAGE_CASES, ids=[c[0] for c in IMAGE_CASES])
def test_11_a_statement_image_out_of_its_form_is_refused_before_anything_is_tagged_and_spends_no_approval(
        ota: Rig, case: str, make: Any, refusal: str) -> None:
    data = statement()
    store, blobs = make(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    approved = statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))]
    for _ in range(2):
        ran = ota.run(*approved, expect=1)
        assert "refused: %s:" % refusal in ran.err and "approval-spent" not in ran.err, ran.err
    assert [a[0] for a in tc.docker_log(ota)] == ["save", "save"] and pushes(ota) == {} and images(ota, RELEASES) == []


def test_11_a_statement_image_with_no_name_of_its_own_is_refused_before_anything_is_tagged_and_goes_once_it_has_one(ota: Rig) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}, docker_names={store: []}))
    path = put_statement(ota, data)
    approved = statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))]
    for _ in range(2):
        ran = ota.run(*approved, expect=1)
        assert "refused: push-image-unnamed:" in ran.err and "approval-spent" not in ran.err, ran.err
    assert [a[0] for a in tc.docker_log(ota) if a[0] in ("tag", "rmi", "push") or "login" in a] == [] and pushes(ota) == {}
    assert images(ota, RELEASES) == []
    ota.edit(lambda a: a["docker_names"].update({store: ["sdv-local/a-statement:built-here"]}))
    ota.run(*approved, expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]


def test_9_an_image_of_two_layers_with_the_root_directory_entry_is_taken(ota: Rig) -> None:
    """the two files may lie in one or two layers, './'-named, beside the root's own directory entry, and nothing else."""
    data = statement()
    store, blobs = statement_image(data, files=[("./", b""), ("./statement.json", data)], more=[[("statement.sig", SIG)]])
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))],
            expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]


def test_9_an_image_whose_layer_is_gzipped_with_dotted_names_is_taken(ota: Rig) -> None:
    """A save from Docker's containerd store may carry gzip layer blobs; its './'-named files are the two files."""
    data = statement()
    store, blobs = statement_image(data, files=[("./statement.json", data), ("./statement.sig", SIG)], gz=True)
    assert base64.b64decode([v for k, v in blobs.items() if k not in (store,)][-1])[:2] == b"\x1f\x8b"
    manifest = json.loads(base64.b64decode(blobs[store]))
    plain = [gzip.decompress(base64.b64decode(blobs[x["digest"]])) for x in manifest["layers"]]
    assert [x["mediaType"] for x in manifest["layers"]] == ["application/vnd.oci.image.layer.v1.tar+gzip"]
    assert json.loads(base64.b64decode(blobs[manifest["config"]["digest"]]))["rootfs"]["diff_ids"] == [
        "sha256:" + hashlib.sha256(tar).hexdigest() for tar in plain]
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))],
            expect=0)
    assert images(ota, RELEASES) == [{"imageDigest": store, "imageTags": ["rel-0007"]}]


@pytest.mark.parametrize("sig,refusal", [(None, "statement-unreadable"), (SIG[:63], "statement-invalid"), (SIG + b"\0", "statement-invalid")],
                         ids=["none-beside", "short", "long"])
def test_11_a_statement_without_its_signature_beside_it_is_refused_before_its_render(ota: Rig, sig: Optional[bytes],
                                                                                      refusal: str) -> None:
    """the statement.sig sign_release.py wrote beside the statement is read with it, 64 bytes, before anything is printed."""
    since = len(ota.log())
    ran = ota.run(*statement_argv(put_statement(ota, statement(), sig=sig), "sha256:" + "f" * 64), expect=1)
    assert "refused: %s:" % refusal in ran.err and "render sha256" not in ran.out and ota.log()[since:] == [] and tc.docker_log(ota) == []


@pytest.mark.skipif(os.name == "nt", reason="a device beside the statement is made by a symlink, which Windows gives no plain account")
def test_11_a_signature_beside_that_is_no_regular_file_is_refused_though_it_reads(ota: Rig) -> None:
    """a device opens and reads (as empty): the signature beside the statement is held to a regular file first."""
    path = put_statement(ota, statement(), sig=None)
    (path.parent / "statement.sig").symlink_to(os.devnull)
    ran = ota.run(*statement_argv(path, "sha256:" + "f" * 64), expect=1)
    assert "refused: statement-unreadable:" in ran.err and "render sha256" not in ran.out and tc.docker_log(ota) == []


def test_11_a_layer_the_save_lacks_is_refused(ota: Rig) -> None:
    data = statement()
    store, blobs = statement_image(data)
    manifest = json.loads(base64.b64decode(blobs[store]))
    del blobs[manifest["layers"][0]["digest"]]
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    approved = statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))]
    assert "refused: statement-image-unreadable:" in ota.run(*approved, expect=1).err and images(ota, RELEASES) == []


def test_11_a_layer_that_does_not_hash_to_its_digest_is_refused(ota: Rig) -> None:
    data = statement()
    store, blobs = statement_image(data)
    manifest = json.loads(base64.b64decode(blobs[store]))
    _other, other_blobs = statement_image(statement(version="9.9.9"))
    other_layer = [v for k, v in other_blobs.items() if k not in (_other,) and b"statement" in base64.b64decode(v)][0]
    blobs[manifest["layers"][0]["digest"]] = other_layer                    # filed under the first layer's digest, another layer's bytes
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    approved = statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))]
    assert "refused: statement-image-unreadable:" in ota.run(*approved, expect=1).err and images(ota, RELEASES) == []


# ================================================================================================= 12: every call

def test_12_every_call_of_the_ota_steps_and_the_statements_push_is_one_plan_lists_and_the_policy_lets_through(ota: Rig,
                                                                                                                tmp_path: Path) -> None:
    data = statement()
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, data)
    ota.run(*statement_argv(path, store) + ["--approve", "push:" + tc.printed_hash(ota.run(*statement_argv(path, store), expect=3))],
            expect=0)
    ota.run("exit-checks", "--capture", tmp_path / "capture", expect=1)
    ota.run("status", expect=0)
    ota.edit(lambda a: a["repositories"][RELEASES]["images"].clear())
    for step in ("ota-lifecycle", "ota-repositories", "ecr-lifecycle", "ecr-repository"):
        ota.go("teardown", step)
    ota.run("verify-gone", expect=0)
    ota.run("plan", "--no-cli", expect=0)
    planned = {tc.sig(c) for c in tc.every_call(ota)}
    assert {tc.sig(e["argv"]) for e in ota.log()} - planned == set()
    sample = [c for c in tc.every_call(ota) if c[:2] == ["ecr", "describe-images"] and RELEASES in c]
    assert [c[c.index("--image-ids") + 1] for c in sample] == ["imageTag=rel-0001"]
    reads = [c for c in tc.every_call(ota) if c[:2] == ["ecr", "list-images"]]
    assert sorted(c[c.index("--repository-name") + 1] for c in reads) == sorted([tc.REPOSITORY, RELEASES, PAYLOAD])
    assert TW.operator_gaps(ota.doc("operator-role", "operator-role-policy"), tc.calls_of(ota)) == []
    assert not tc.clean6("".join(x.text for x in ota.said))


def test_12_the_docstring_and_the_readme_say_what_ota3_added() -> None:
    def fold(text: str) -> str:
        return " ".join(text.replace("`", "").split())

    doc = fold(str(TW.__doc__))
    readme = fold((tc.REPO / "sdv" / "cloud" / "README.md").read_text(encoding="utf-8"))
    for said in ("THE RELEASE REPOSITORIES: TWIN_ECR=1 adds two more steps right after ecr-lifecycle",
                 "the tag rel-NNNN (a test statement's test-NNNN), the statement's own sequence in at least four digits",
                 "refused when the state records that tag pushed, or another statement, signature or image under it "
                 "(statement-tag-used), and when the repository holds the tag (statement-tag-taken",
                 "a push of the same statement and image that ended sending or unverified is taken up again",
                 "its layers holding the statement file's bytes and the statement.sig beside it, and nothing else"):
        assert said in doc, said
    for said in ("## The release repositories", "Each tag is used once and never moved",
                 "a rollback is a newer statement naming the older image", "The operator role's policy does not move",
                 "keeps the newest 10 test statements of `sdv-twin/releases` and every release statement",
                 "A push that never ended is taken up again",
                 "Nothing else may lie in the image", "is held byte for byte to the statement.sig beside the file"):
        assert fold(said) in readme, said
