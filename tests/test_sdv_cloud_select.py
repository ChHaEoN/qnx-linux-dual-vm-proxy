"""twinctl select: one `config` desired image_id for a car, refused unless a pushed statement names it.

NO AWS CALL IS MADE HERE, AND NO CREDENTIAL IS READ: this file drives tests/test_sdv_cloud.py's rig and its stand-in for the CLI and
for docker (tests/twin_stub_aws.py). The fixture values are tests/test_sdv_cloud.py's, put together when the tests run, and the
fixture statements (tests/fixtures/ota/release/): documentation values only. No statement here is signed (twinctl never verifies
one: the board does), so a signature here is 64 bytes of a test's own.

What is held here, by number (each numbered test is named test_<number>_...)
  sl1  an image ID not `sha256:` and 64 lower-case hex digits is refused (select-id-form) before anything is read or printed
  sl2  an ID no `pushed` statement record names is refused (select-unsigned) before anything is printed: none at all, one
       `sending` or `unverified`, a pushed record of another image_id, one written with no statement note, or one without
       image_id, one whose note is another statement's, and the statement image's own digests (its config digest, its store ID);
       a pushed test statement's image is selected as a release's
  sl2b `push --statement` records the statement's image_id, kind and sequence beside its three facts, before the tag (a push its
       read-back leaves `unverified` keeps it) and when a push is taken up again, and select takes exactly that record
  sl3  the render, its hash and the approval: printed, then written only with `--approve select:<that hash>`; another render's
       or another step's approval refused; the hash moves with the ID, the car and the statement record it stands on; the
       approval's use on the trail; a newer pushed statement of the kind naming another image said in the printing
  sl4  the payload is exactly {"state":{"desired":{"image_id":ID}}}, sent by one `iot-data update-thing-shadow --shadow-name config`
  sl5  under --rehearsal it is refused (select-rehearsal) before anything is read or printed
  sl6  a car the names file gives no thing, or whose thing step is not on record as made, is refused before anything is printed
  sl7  a breaker alarm missing, in ALARM or with its actions disabled refuses the write under the approval, which it does not spend
  sl8  one write per printing; the state's record (`select`: image_id, car, time, status) written before the send and set after
       the reply; a write the service refused is recorded `failed`; a second write, of another image, sends that image
  sl9  no thing name, account id or endpoint in any printed line: the reply goes through the redactor

Does not demonstrate: anything of the account (what the shadow service answers, the operator role's grant), that the connector
takes the selection on the Orin, that the board verifies the statement, or any timing.
"""
import base64
import hashlib
import io
import json
import tarfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_sdv_cloud as tc

TW = tc.TW
Rig = tc.Rig
Ran = tc.Ran

RELEASES = "sdv-twin/releases"
KEY = RELEASES + ":rel-0007"
FIXTURES = tc.REPO / "tests" / "fixtures" / "ota" / "release"
RELEASE = json.loads((FIXTURES / "statement.canonical.json").read_bytes())       # a fixture: a release, sequence 7
TEST_STATEMENT = json.loads((FIXTURES / "statement-test.json").read_bytes())       # a fixture: a test statement, sequence 1
ID = str(RELEASE["image_id"])
OTHER = "sha256:" + "5" * 64
SIG = hashlib.sha512(b"a test's 64 bytes in a signature's place: nothing here is signed").digest()
DROP = object()
CARS = {2: tc.j(tc.PREFIX, "-car-b"), 3: tc.j(tc.PREFIX, "-car-c")}


def canonical(value: Any) -> bytes:
    """release.py's canonical encoding: sorted keys, compact, ASCII."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("ascii")


DATA = canonical(RELEASE)
SHA = hashlib.sha256(DATA).hexdigest()


def state_of(rig: Rig) -> Dict[str, Any]:
    return dict(json.loads((rig.state / "state.json").read_text(encoding="utf-8")))


def put_state(rig: Rig, state: Dict[str, Any]) -> None:
    (rig.state / "state.json").write_text(json.dumps(state, indent=1), encoding="utf-8")


def plant(rig: Rig, status: str = "pushed", key: str = KEY, note: Any = None, **change: Any) -> None:
    """A statement push on record as cmd_push_statement writes one, under `key` in STATUS: its push record (`change` sets a field of
    it, DROP removes one) and its statement note (image_id, kind, sequence, the statement's sha256; `note` replaces it, DROP leaves
    it out: a push with no note)."""
    record = {"tag": key.split(":", 1)[1], "store_id": "sha256:" + "a" * 64, "config_digest": "sha256:" + "d" * 64,
              "statement_sha256": SHA, "signature_sha256": hashlib.sha256(SIG).hexdigest(), "status": status,
              "at": "2026-12-12T00:00:00Z"}
    if status == "pushed":
        record["manifest_digest"] = record["store_id"]
    for k, x in change.items():
        if x is DROP:
            record.pop(k, None)
        else:
            record[k] = x
    s = state_of(rig)
    s.setdefault("pushes", {})[key] = record
    if note is not DROP:
        s.setdefault("statements", {})[key] = ({"image_id": ID, "kind": "release", "sequence": 7, "statement_sha256": SHA}
                                               if note is None else note)
    put_state(rig, s)


def sel(rig: Rig, *more: Any, image_id: str = ID, expect: Optional[int] = None) -> Ran:
    return rig.run("select", "--image-id", image_id, *more, expect=expect)


def nothing_said(rig: Rig) -> bool:
    said = rig.state / "approvals.jsonl"
    return not said.exists() or '"select"' not in said.read_text(encoding="utf-8")


def payload_line(ran: Ran) -> Any:
    lines = [x for x in ran.out.split("\n") if x.startswith("{") and "image_id" in x]
    assert len(lines) == 1, ran.out
    return json.loads(lines[0])


# ================================================================================================= rigs

@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """The whole table applied once, with the notice topic, and a pushed statement naming ID on record. Tests work on a copy."""
    rig = Rig(tmp_path_factory.mktemp("built") / "twin").build()
    plant(rig)
    return rig


@pytest.fixture
def twin(tmp_path: Path, built: Rig) -> Rig:
    return built.copy(tmp_path / "twin")


@pytest.fixture(scope="module")
def started(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    return Rig(tmp_path_factory.mktemp("started") / "twin").start()


@pytest.fixture
def rig(tmp_path: Path, started: Rig) -> Rig:
    return started.copy(tmp_path / "rig", logs=False)


@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> Rig:
    """TWIN_ECR=1 and the four ECR steps applied, each approved as shown (tests/test_sdv_cloud_releases.py's rig)."""
    rig = tc.with_keys(Rig(tmp_path_factory.mktemp("made") / "twin").start(), pull=False)
    rig.run("plan", "--no-cli", expect=0)
    for step in ("ecr-repository", "ecr-lifecycle", "ota-repositories", "ota-lifecycle"):
        rig.go("apply", step)
    return rig


@pytest.fixture
def ota(tmp_path: Path, made: Rig) -> Rig:
    return tc.with_keys(made.copy(tmp_path / "ota"), pull=False)


# ================================================================================================= sl1, sl5: refused first

@pytest.mark.parametrize("bad", [
    "", "sha256:", "sha256:" + "1" * 63, "sha256:" + "1" * 65, "sha256:" + "A" * 64, "sha256:" + "g" * 64, "sha512:" + "1" * 64,
    "1" * 64, " " + ID, ID + " ", ID + "\n", "SHA256:" + "1" * 64, "sha256-" + "1" * 64,
    "sha256:" + "1" * 32, "sha256:" + "1" * 64 + "a", "sha256::" + "1" * 64,
], ids=["empty", "prefix-only", "short", "long", "upper", "not-hex", "sha512", "no-prefix", "space-before", "space-after", "newline",
        "upper-prefix", "dash", "half", "trailing-hex", "double-colon"])
def test_sl1_an_id_out_of_its_form_is_refused_before_anything_is_read_or_printed(twin: Rig, bad: str) -> None:
    before = len(twin.log())
    ran = sel(twin, image_id=bad, expect=1)
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-id-form: "), ran.err
    assert len(twin.log()) == before and nothing_said(twin) and "select" not in state_of(twin)


def test_sl1_the_id_form_is_checked_before_the_state_directory_is_even_named(tmp_path: Path) -> None:
    ran = tc.twinctl(["select", "--image-id", "sha256:" + "1" * 63], {"TWIN_STATE": ""})
    assert ran.rc == 1 and ran.err.startswith("twinctl: refused: select-id-form: ")


@pytest.mark.parametrize("more", [[], ["--car", "3"], ["--approve", "select:" + "0" * 64]], ids=["plain", "car", "approve"])
def test_sl5_under_the_rehearsal_it_is_refused_before_anything_is_read_or_printed(twin: Rig, more: List[str]) -> None:
    before = len(twin.log())
    ran = twin.run("--rehearsal", "select", "--image-id", ID, *more, expect=1)
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-rehearsal: "), ran.err
    assert len(twin.log()) == before and nothing_said(twin) and "select" not in state_of(twin)


# ================================================================================================= sl2: only a pushed statement's image

UNSIGNED: List[Tuple[str, Dict[str, Any], str]] = [
    ("sending", dict(status="sending"), ID),
    ("unverified", dict(status="unverified"), ID),
    ("another-image-id", dict(note={"image_id": OTHER, "kind": "release", "sequence": 7, "statement_sha256": SHA}), ID),
    ("before-ota8-no-note", dict(note=DROP), ID),
    ("note-without-image-id", dict(note={"kind": "release", "sequence": 7, "statement_sha256": SHA}), ID),
    ("note-of-another-statement", dict(note={"image_id": ID, "kind": "release", "sequence": 7, "statement_sha256": "0" * 64}), ID),
    ("note-without-statement-sha256", dict(note={"image_id": ID, "kind": "release", "sequence": 7}), ID),
    ("record-and-note-without-statement-sha256", dict(statement_sha256=DROP, note={"image_id": ID, "kind": "release", "sequence": 7}),
     ID),
    ("the-statement-images-config-digest", dict(config_digest=OTHER), OTHER),
    ("the-statement-images-store-id", dict(store_id=OTHER, manifest_digest=OTHER), OTHER),
    ("another-repositorys-record", dict(key="sdv-twin/hard-brake-hazard:1.1.0-arm64"), ID),
]


@pytest.mark.parametrize("case,change,image_id", UNSIGNED, ids=[c[0] for c in UNSIGNED])
def test_sl2_an_id_no_pushed_statement_record_names_is_refused_before_anything_is_printed(twin: Rig, case: str, change: Dict[str, Any],
                                                                                          image_id: str) -> None:
    s = state_of(twin)
    s.pop("pushes")
    s.pop("statements")
    put_state(twin, s)
    plant(twin, **change)
    before = len(twin.log())
    ran = sel(twin, image_id=image_id, expect=1)
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-unsigned: "), ran.err
    assert len(twin.log()) == before and nothing_said(twin) and "select" not in state_of(twin)
    assert image_id not in ran.err


def test_sl2_with_no_statement_record_at_all_it_is_refused(twin: Rig) -> None:
    s = state_of(twin)
    s.pop("pushes")
    s.pop("statements")
    put_state(twin, s)
    assert sel(twin, expect=1).err.startswith("twinctl: refused: select-unsigned: ")


def test_sl2_the_pushed_record_naming_the_id_is_taken_and_another_pushed_record_beside_it_changes_nothing(twin: Rig) -> None:
    plant(twin, key=RELEASES + ":rel-0008", note={"image_id": OTHER, "kind": "release", "sequence": 8, "statement_sha256": SHA})
    ran = sel(twin, expect=3)
    assert "  statement: %s (release, sequence 7)" % KEY in ran.out.split("\n"), ran.out
    assert RELEASES + ":rel-0008" not in ran.out


def test_sl2_a_pushed_test_statements_image_is_selectable(twin: Rig) -> None:
    """A test statement's image is selected as a release's is (an OTA-M day selects one): select reads the note, not its kind."""
    s = state_of(twin)
    s.pop("pushes")
    s.pop("statements")
    put_state(twin, s)
    plant(twin, key=RELEASES + ":test-0001", note={"image_id": ID, "kind": "test", "sequence": 1, "statement_sha256": SHA})
    ran = sel(twin, expect=3)
    assert "  statement: %s:test-0001 (test, sequence 1)" % RELEASES in ran.out.split("\n"), ran.out


# ================================================================================================= sl2b: push --statement records it

def layer(files: List[Tuple[str, bytes]]) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as tf:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return out.getvalue()


def statement_image(data: bytes, sig: bytes = SIG, files: Optional[List[Tuple[str, bytes]]] = None, arch: str = "arm64",
                    runnable: Optional[Dict[str, Any]] = None) -> Tuple[str, Dict[str, str]]:
    """A statement image as the docker stand-in's `save` gives it: (its store ID, its blobs in base64 by digest), one layer holding
    `files` (statement.json and statement.sig by default) at its root."""
    tars = [layer([("statement.json", data), ("statement.sig", sig)] if files is None else files)]
    lds = ["sha256:" + hashlib.sha256(tar).hexdigest() for tar in tars]
    config = json.dumps({"architecture": arch, "os": "linux", "config": dict(runnable or {}),
                         "rootfs": {"type": "layers", "diff_ids": lds}}, sort_keys=True).encode()
    cfg = "sha256:" + hashlib.sha256(config).hexdigest()
    manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                           "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cfg, "size": len(config)},
                           "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": ld, "size": len(tar)}
                                      for ld, tar in zip(lds, tars)]}, sort_keys=True).encode()
    store = "sha256:" + hashlib.sha256(manifest).hexdigest()
    return store, {d: base64.b64encode(b).decode("ascii") for d, b in [(cfg, config), (store, manifest)] + list(zip(lds, tars))}


def put_statement(rig: Rig, data: bytes, sig: bytes = SIG) -> Path:
    """The statement file and the statement.sig beside it, as sign_release.py writes both into one directory."""
    (rig.inputs / "statement.sig").write_bytes(sig)
    p = rig.inputs / "statement.json"
    p.write_bytes(data)
    return p


def push_statement(rig: Rig, path: Path, store: str, expect: int = 0) -> Ran:
    argv = ["push", "--statement", str(path), "--store-id", store, "--docker", tc.docker_prefix()]
    digest = tc.printed_hash(rig.run(*argv, expect=3))
    return rig.run(*argv, "--approve", "push:" + digest, expect=expect)


@pytest.mark.parametrize("which,key,kind,seq", [("release", KEY, "release", 7), ("test", RELEASES + ":test-0001", "test", 1)])
def test_sl2b_push_statement_records_the_image_id_kind_and_sequence_beside_its_three_facts(ota: Rig, which: str, key: str, kind: str,
                                                                                         seq: int) -> None:
    st = RELEASE if which == "release" else TEST_STATEMENT
    data = canonical(st)
    store, blobs = statement_image(data)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    push_statement(ota, put_statement(ota, data), store)
    s = state_of(ota)
    assert s["pushes"][key]["status"] == "pushed"
    assert {k: s["pushes"][key][k] for k in ("config_digest", "statement_sha256", "signature_sha256")} == {
        "config_digest": json.loads(base64.b64decode(blobs[store]))["config"]["digest"],
        "statement_sha256": hashlib.sha256(data).hexdigest(), "signature_sha256": hashlib.sha256(SIG).hexdigest()}
    assert s["statements"] == {key: {"image_id": st["image_id"], "kind": kind, "sequence": seq,
                                     "statement_sha256": hashlib.sha256(data).hexdigest()}}


def test_sl2b_a_statement_push_refused_before_its_tag_records_no_statement(ota: Rig) -> None:
    store, blobs = statement_image(DATA, files=[("statement.json", DATA), ("statement.sig", SIG), ("key.pem", b"x")])
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    ran = push_statement(ota, put_statement(ota, DATA), store, expect=1)
    assert "refused: statement-image-unreadable:" in ran.err and "statements" not in state_of(ota)


def test_sl2b_the_record_a_real_push_writes_is_the_one_select_takes(ota: Rig, twin: Rig) -> None:
    s = state_of(twin)
    s.pop("pushes")
    s.pop("statements")
    put_state(twin, s)
    assert sel(twin, expect=1).err.startswith("twinctl: refused: select-unsigned: ")
    store, blobs = statement_image(DATA)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    push_statement(ota, put_statement(ota, DATA), store)
    pushed = state_of(ota)
    s = state_of(twin)
    s["pushes"], s["statements"] = pushed["pushes"], pushed["statements"]
    put_state(twin, s)
    ran = sel(twin, expect=3)
    assert "  statement: %s (release, sequence 7)" % KEY in ran.out.split("\n")


def test_sl2b_the_note_stands_before_the_tag_so_a_push_its_read_back_leaves_unverified_keeps_it(ota: Rig) -> None:
    """The note is written once the image is proved, before the tag: a push whose read-back gives another digest ends `unverified`
    with its note on record, so the push taken up again, which the registry's read may record `pushed`, is selectable."""
    store, blobs = statement_image(DATA)
    ref = tc.REGISTRY + "/" + KEY
    ota.edit(lambda a: a.update(docker_images={store: blobs}, push_digest={ref: "sha256:" + "b" * 64}))
    ran = push_statement(ota, put_statement(ota, DATA), store, expect=1)
    assert "refused: pushed-digest-differs:" in ran.err, ran.err
    s = state_of(ota)
    assert s["pushes"][KEY]["status"] == "unverified"
    assert s["statements"] == {KEY: {"image_id": ID, "kind": "release", "sequence": 7, "statement_sha256": SHA}}


def test_sl2b_a_push_taken_up_again_writes_its_note(ota: Rig) -> None:
    """A push on record as `unverified` with no note (recorded with no note) taken up again, the store ID under its tag: recorded
    `pushed` with nothing sent, and its note written, so its image is selectable (a `pushed` tag is never pushed again)."""
    store, blobs = statement_image(DATA)
    ota.edit(lambda a: a.update(docker_images={store: blobs}))
    path = put_statement(ota, DATA)
    push_statement(ota, path, store)
    s = state_of(ota)
    s["pushes"][KEY]["status"] = "unverified"
    s["pushes"][KEY].pop("manifest_digest", None)
    s.pop("statements")
    put_state(ota, s)
    ran = push_statement(ota, path, store)
    assert "recorded as pushed, nothing sent" in ran.out, ran.out
    s = state_of(ota)
    assert s["pushes"][KEY]["status"] == "pushed"
    assert s["statements"] == {KEY: {"image_id": ID, "kind": "release", "sequence": 7, "statement_sha256": SHA}}


# ================================================================================================= sl3, sl4: the render and the write

def test_sl3_sl4_it_is_printed_and_written_only_with_its_own_approval_after_the_operators_identity(twin: Rig) -> None:
    since = calls = len(twin.log())
    ran = sel(twin, expect=3)
    digest = tc.printed_hash(ran)
    assert len(twin.log()) == calls and not tc.clean(ran.text)                                 # nothing sent, not even the caller's read
    lines = ran.out.split("\n")
    assert "  statement: %s (release, sequence 7)" % KEY in lines and "  image_id: " + ID in lines
    assert payload_line(ran) == {"state": {"desired": {"image_id": ID}}}
    assert "update-thing-shadow" in ran.out and "--shadow-name config" in ran.out
    assert "twinctl select --image-id %s --approve select:%s" % (ID, digest) in ran.out
    assert "approval-for-another-render" in sel(twin, "--approve", "select:" + "0" * 64, expect=1).err
    assert "approval-for-another-step" in sel(twin, "--approve", "cockpit-desired:" + digest, expect=1).err
    assert "approval-for-another-step" in sel(twin, "--approve", "push:" + digest, expect=1).err
    plant(twin, key=RELEASES + ":rel-0008", note={"image_id": OTHER, "kind": "release", "sequence": 8, "statement_sha256": SHA})
    other = sel(twin, image_id=OTHER, expect=3)
    assert tc.printed_hash(other) != digest and payload_line(other) == {"state": {"desired": {"image_id": OTHER}}}
    assert len(twin.log()) == calls
    twin.edit(lambda a: a.update(identity={"UserId": "AIDAEXAMPLE", "Arn": "arn:aws:iam::%s:user/someone" % tc.ACCOUNT}))
    assert "identity-not-the-operator-role" in sel(twin, "--approve", "select:" + digest, expect=1).err
    assert twin.writes(since) == []
    twin.edit(lambda a: a.update(identity=tc.new_account()["identity"]))
    done = sel(twin, "--approve", "select:" + digest, expect=0)
    body = tc.one_reply_file(twin, "select")
    reply = tc.one_reply_file(twin, "select-reply")
    assert twin.writes(since) == [["iot-data", "update-thing-shadow", "--thing-name", tc.THING, "--shadow-name", "config",
                                   "--cli-binary-format", "raw-in-base64-out", "--payload", "file://" + body.as_posix(), reply.as_posix()]]
    assert json.loads(body.read_text(encoding="ascii")) == {"state": {"desired": {"image_id": ID}}}
    assert body.read_bytes() == canonical({"state": {"desired": {"image_id": ID}}}) + b"\n"
    assert twin.account()["things"][tc.THING]["shadows"]["config"] == {"state": {"desired": {"image_id": ID}}}
    assert "select: written; the service's reply:" in done.out and not tc.clean(done.text)
    trail = [json.loads(x) for x in (twin.state / "approvals.jsonl").read_text(encoding="utf-8").split("\n") if x.strip()]
    assert [r["hash"] for r in trail if r["step"] == "select" and r["event"] == "used"] == [digest]


def newer_lines(ran: Ran) -> List[str]:
    return [x for x in ran.out.split("\n") if "newer" in x]


def test_sl3_a_newer_statement_of_its_kind_naming_another_image_is_said_in_the_printing(twin: Rig) -> None:
    """ota-lite looks a statement up at its kind's spent sequence + 1 only: a board past sequence 7 takes ID only by a newer
    statement naming it, and the printing says so when a pushed statement of the kind with a higher sequence names another image."""
    assert newer_lines(sel(twin, expect=3)) == []
    plant(twin, key=RELEASES + ":rel-0006", note={"image_id": OTHER, "kind": "release", "sequence": 6, "statement_sha256": SHA})
    plant(twin, key=RELEASES + ":test-0009", note={"image_id": OTHER, "kind": "test", "sequence": 9, "statement_sha256": SHA})
    plant(twin, key=RELEASES + ":rel-0010", status="unverified",
          note={"image_id": OTHER, "kind": "release", "sequence": 10, "statement_sha256": SHA})
    assert newer_lines(sel(twin, expect=3)) == []                    # older, of another kind, or not pushed: nothing said
    plant(twin, key=RELEASES + ":rel-0008", note={"image_id": OTHER, "kind": "release", "sequence": 8, "statement_sha256": SHA})
    plant(twin, key=RELEASES + ":rel-0009", note={"image_id": OTHER, "kind": "release", "sequence": 9, "statement_sha256": SHA})
    assert newer_lines(sel(twin, expect=3)) == [
        "  a newer release statement is on record (sequence 9) naming another image: a board past sequence 7 takes this image only "
        "by a newer statement naming it"]
    plant(twin, key=RELEASES + ":rel-0011", note={"image_id": ID, "kind": "release", "sequence": 11, "statement_sha256": SHA})
    assert newer_lines(sel(twin, expect=3)) == []                    # the newest names ID itself


def test_sl3_the_render_hash_covers_the_statement_record_it_stands_on(twin: Rig) -> None:
    digest = tc.printed_hash(sel(twin, expect=3))
    plant(twin, key=RELEASES + ":rel-0009", note={"image_id": ID, "kind": "release", "sequence": 9, "statement_sha256": SHA})
    ran = sel(twin, expect=3)
    assert tc.printed_hash(ran) != digest
    assert "  statement: %s:rel-0009 (release, sequence 9)" % RELEASES in ran.out.split("\n")
    assert "approval-for-another-render" in sel(twin, "--approve", "select:" + digest, expect=1).err
    assert [w for w in twin.writes() if w[1] == "update-thing-shadow"] == []


def test_sl4_the_render_is_held_to_its_hash_and_its_payload_has_one_key(twin: Rig) -> None:
    """The payload, as printed, as written and as sent: image_id and nothing else of config."""
    ran = sel(twin, expect=3)
    assert payload_line(ran) == {"state": {"desired": {"image_id": ID}}}
    for word in ("rate_hz", "paths", "scenario", "reported"):
        assert word not in ran.out
    sel(twin, "--approve", "select:" + tc.printed_hash(ran), expect=0)
    shadows = twin.account()["things"][tc.THING]["shadows"]
    assert shadows["config"] == {"state": {"desired": {"image_id": ID}}}
    assert [w[4:6] for w in twin.writes() if w[:2] == ["iot-data", "update-thing-shadow"]][-1:] == [["--shadow-name", "config"]]


# ================================================================================================= sl6: the car

def test_sl6_the_twins_thing_not_made_is_refused_before_anything_is_printed(rig: Rig) -> None:
    plant(rig)
    before = len(rig.log())
    ran = sel(rig, expect=1)                                                           # literals and a baseline, nothing made
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-needs-thing: ") and len(rig.log()) == before
    assert rig.writes() == [] and "select" not in state_of(rig) and nothing_said(rig)


def test_sl6_a_fleet_car_is_written_only_once_its_thing_is_on_record(twin: Rig) -> None:
    ran = sel(twin, "--car", "3", expect=1)                                            # no name for car 3
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-car-unknown: ")
    twin.extra.update({"TWIN_FLEET_THING_%d" % k: thing for k, thing in CARS.items()})
    twin.run("literals", expect=0)
    twin.edit(lambda a: a["things"].update({thing: {"shadows": {}, "principals": {}} for thing in CARS.values()}))
    since = len(twin.log())
    ran = sel(twin, "--car", "3", expect=1)
    assert ran.out == "" and ran.err.startswith("twinctl: refused: select-needs-thing: ") and "fleet-thing-3" in ran.err
    s = state_of(twin)
    s["steps"]["fleet-thing-3"] = {"status": "created"}
    put_state(twin, s)
    mine = tc.printed_hash(sel(twin, expect=3))
    ran = sel(twin, "--car", "3", expect=3)
    found = tc.printed_hash(ran)
    assert found != mine and not tc.clean(ran.text) and CARS[3] not in ran.text
    assert "twinctl select --image-id %s --car 3 --approve select:%s" % (ID, found) in ran.out
    sel(twin, "--car", "3", "--approve", "select:" + found, expect=0)
    writes = twin.writes(since)
    assert len(writes) == 1 and writes[0][2:4] == ["--thing-name", CARS[3]] and writes[0][4:6] == ["--shadow-name", "config"]
    things = twin.account()["things"]
    assert things[CARS[3]]["shadows"]["config"] == {"state": {"desired": {"image_id": ID}}} and things[CARS[2]]["shadows"] == {}
    assert [(r["image_id"], r["car"], r["status"]) for r in state_of(twin)["select"]] == [(ID, 3, "written")]
    twin.run("select", "--image-id", ID, "--car", "4", expect=2)                    # no such car: the command line is refused


# ================================================================================================= sl7: the breaker

@pytest.mark.parametrize("case", ["alarm", "actions-disabled", "missing"])
def test_sl7_a_breaker_not_armed_refuses_the_write_and_keeps_the_approval(twin: Rig, case: str) -> None:
    digest = tc.printed_hash(sel(twin, expect=3))
    saved = twin.account()["alarms"]
    name = sorted(saved)[0]

    def spoil(a: Dict[str, Any]) -> None:
        if case == "alarm":
            a["alarms"][name]["StateValue"] = "ALARM"
        elif case == "actions-disabled":
            a["alarms"][name]["ActionsEnabled"] = False
        else:
            a["alarms"].pop(name)
    twin.edit(spoil)
    for _ in range(2):
        ran = sel(twin, "--approve", "select:" + digest, expect=1)
        assert ran.err.startswith("twinctl: refused: select-breaker-not-armed: "), ran.err
        assert "approval-spent" not in ran.err and not tc.clean(ran.text) and name not in ran.text
    assert [w for w in twin.writes() if w[1] == "update-thing-shadow"] == [] and "select" not in state_of(twin)
    twin.edit(lambda a: a.update(alarms=saved))
    sel(twin, "--approve", "select:" + digest, expect=0)
    assert [r["status"] for r in state_of(twin)["select"]] == ["written"]


# ================================================================================================= sl8, sl9: one write, on record, redacted

WRAPPER = """import json, os, subprocess, sys
if "update-thing-shadow" in sys.argv:
    state = json.load(open(os.path.join(os.environ["TWIN_STATE"], "state.json"), encoding="utf-8"))
    with open(os.path.join(os.environ["STUB_AWS_DIR"], "seen.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(state.get("select")) + "\\n")
done = subprocess.run([sys.executable, @STUB@] + sys.argv[1:])
if done.returncode == 0 and "update-thing-shadow" in sys.argv:
    reply = sys.argv[sys.argv.index("--payload") + 2]
    doc = json.load(open(reply, encoding="utf-8"))
    doc.update({"thingName": @THING@, "endpoint": @ENDPOINT@, "account": @ACCOUNT@})
    open(reply, "w", encoding="utf-8").write(json.dumps(doc))
sys.exit(done.returncode)
"""


def wrap(twin: Rig, tmp_path: Path) -> None:
    wrapper = tmp_path / "select_wrapper.py"
    wrapper.write_text(WRAPPER.replace("@STUB@", repr(str(tc.STUB))).replace("@THING@", repr(tc.THING))
                       .replace("@ENDPOINT@", repr(tc.ENDPOINT)).replace("@ACCOUNT@", repr(tc.ACCOUNT)), encoding="utf-8")
    twin.extra["TWIN_AWS"] = str(wrapper)


def test_sl8_one_write_per_printing_on_record_before_it_is_sent_and_set_after_the_reply(twin: Rig, tmp_path: Path) -> None:
    wrap(twin, tmp_path)
    digest = tc.printed_hash(sel(twin, expect=3))
    sel(twin, "--approve", "select:" + digest, expect=0)
    seen = [json.loads(x) for x in (twin.stub / "seen.jsonl").read_text(encoding="utf-8").split("\n") if x.strip()]
    assert len(seen) == 1 and [(r["image_id"], r["car"], r["status"]) for r in seen[0]] == [(ID, None, "sending")]
    record = state_of(twin)["select"]
    assert [(r["image_id"], r["car"], r["status"]) for r in record] == [(ID, None, "written")] and record[0]["at"]
    assert sorted(record[0]) == ["at", "car", "image_id", "status"]
    ran = sel(twin, "--approve", "select:" + digest, expect=1)
    assert ran.err.startswith("twinctl: refused: approval-spent: ")
    assert len([w for w in twin.writes() if w[1] == "update-thing-shadow"]) == 1 and len(state_of(twin)["select"]) == 1
    # printed again, approved again: a second write, a second record
    sel(twin, "--approve", "select:" + tc.printed_hash(sel(twin, expect=3)), expect=0)
    assert len([w for w in twin.writes() if w[1] == "update-thing-shadow"]) == 2
    assert [r["status"] for r in state_of(twin)["select"]] == ["written", "written"]


def test_sl8_a_second_selection_of_another_image_sends_that_image(twin: Rig) -> None:
    """The payload's file is written anew for every write: the second, of another image, sends that image, as its render says."""
    sel(twin, "--approve", "select:" + tc.printed_hash(sel(twin, expect=3)), expect=0)
    plant(twin, key=RELEASES + ":rel-0008", note={"image_id": OTHER, "kind": "release", "sequence": 8, "statement_sha256": SHA})
    sel(twin, "--approve", "select:" + tc.printed_hash(sel(twin, image_id=OTHER, expect=3)), image_id=OTHER, expect=0)
    want = {"state": {"desired": {"image_id": OTHER}}}
    assert twin.account()["things"][tc.THING]["shadows"]["config"] == want
    bodies = [json.loads(p.read_text(encoding="ascii")) for p in (twin.state / "replies").glob("select-*.json") if "reply" not in p.name]
    assert len(bodies) == 2 and want in bodies                                       # each image has its own file
    assert [(r["image_id"], r["status"]) for r in state_of(twin)["select"]] == [(ID, "written"), (OTHER, "written")]


def test_sl8_a_write_the_service_refused_is_recorded_as_failed_and_said_so(twin: Rig) -> None:
    digest = tc.printed_hash(sel(twin, expect=3))
    twin.edit(lambda a: a["things"].pop(tc.THING))                                     # the stand-in has no such thing: its update fails
    ran = sel(twin, "--approve", "select:" + digest, expect=1)
    assert ran.err.startswith("twinctl: refused: select-failed: ") and "written" not in ran.out and not tc.clean(ran.text)
    assert [(r["image_id"], r["car"], r["status"]) for r in state_of(twin)["select"]] == [(ID, None, "failed")]


def test_sl8_two_cars_selected_at_once_each_get_the_image_approved_for_it(twin: Rig, tmp_path: Path) -> None:
    """With one payload file the first car was told to install the image approved for the second."""
    twin.extra.update({"TWIN_FLEET_THING_%d" % k: thing for k, thing in CARS.items()})
    twin.run("literals", expect=0)
    twin.edit(lambda a: a["things"].update({thing: {"shadows": {}, "principals": {}} for thing in CARS.values()}))
    s = state_of(twin)
    for k in CARS:
        s["steps"]["fleet-thing-%d" % k] = {"status": "created"}
    put_state(twin, s)
    plant(twin, key=RELEASES + ":rel-0008", note={"image_id": OTHER, "kind": "release", "sequence": 8, "statement_sha256": SHA})
    mine = tc.printed_hash(sel(twin, "--car", "2", expect=3))
    theirs = tc.printed_hash(sel(twin, "--car", "3", image_id=OTHER, expect=3))
    env = tc.second_run(tmp_path, ["select", "--image-id", OTHER, "--car", "3", "--approve", "select:" + theirs])
    twin.run("select", "--image-id", ID, "--car", "2", "--approve", "select:" + mine, env=env, expect=0)
    assert (tmp_path / "marker").read_text().startswith("0 "), (tmp_path / "marker").read_text()
    things = twin.account()["things"]
    assert things[CARS[2]]["shadows"]["config"] == {"state": {"desired": {"image_id": ID}}}
    assert things[CARS[3]]["shadows"]["config"] == {"state": {"desired": {"image_id": OTHER}}}


def test_sl8_a_reply_that_does_not_hold_the_approved_image_is_not_written(twin: Rig, tmp_path: Path) -> None:
    wrapper = tmp_path / "odd_reply.py"
    text = json.dumps({"state": {"desired": {"image_id": OTHER}}})
    wrapper.write_text(tc.ODD_REPLY.replace("@STUB@", repr(str(tc.STUB))).replace("@REPLY@", repr(text)), encoding="utf-8")
    digest = tc.printed_hash(sel(twin, expect=3))
    ran = twin.run("select", "--image-id", ID, "--approve", "select:" + digest, env={"TWIN_AWS": str(wrapper)}, expect=1)
    assert ran.err.startswith("twinctl: refused: select-unverified: ") and "written" not in ran.out
    assert [r["status"] for r in state_of(twin)["select"]] == ["unverified"]


def test_sl9_no_thing_name_account_or_endpoint_in_any_printed_line(twin: Rig, tmp_path: Path) -> None:
    wrap(twin, tmp_path)
    shown = sel(twin, expect=3)
    done = sel(twin, "--approve", "select:" + tc.printed_hash(shown), expect=0)
    reply = json.loads(tc.one_reply_file(twin, "select-reply").read_text(encoding="utf-8"))
    assert reply["thingName"] == tc.THING and reply["account"] == tc.ACCOUNT                   # the file holds them, the print does not
    for ran in (shown, done):
        for value in (tc.THING, tc.ACCOUNT, tc.ENDPOINT, tc.PREFIX):
            assert value not in ran.out and value not in ran.err
        assert not tc.clean(ran.text)
    assert "select: written; the service's reply:" in done.out


# ================================================================================================= the docstring and the README

def test_the_docstring_and_the_readme_name_select_and_its_refusals() -> None:
    def fold(text: str) -> str:
        return " ".join(text.replace("`", "").split())

    doc = fold(str(TW.__doc__))
    readme = fold((tc.REPO / "sdv" / "cloud" / "README.md").read_text(encoding="utf-8"))
    for word in ("select --image-id", "select-id-form", "select-unsigned", "select-rehearsal", "select-car-unknown",
                 "select-needs-thing", "select-breaker-not-armed", "select-failed", "--approve select:HASH"):
        assert word in doc, word
        assert word in readme, word
    assert "sign_release.py image" in readme and "until it changes" not in readme
    assert readme.index("## Select: the image") > readme.index("## The cockpit keys") and \
        readme.index("## Select: the image") < readme.index("## What it is not")
    assert "statements" in doc and "image_id, kind, sequence" in doc
    for words in ("select stands on the state's record of the push, not on the registry", "read from statements, never from the push's record",
                  "takes the image only by a newer statement naming it"):
        assert words in doc, words
        assert words in readme, words
