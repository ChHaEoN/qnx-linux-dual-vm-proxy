"""sign_release.py image: a signed release statement's image, FROM scratch for linux/arm64.

NO DOCKER RUNS HERE AND NOTHING IS BUILT: `image` is given a stand-in for docker (written into pytest's temporary directory) that
records its argv and makes, from the build directory, the blobs a `docker save` stream of such an image would hold. No statement
is signed here (`image` never reads a key or a ledger): the statements are the release fixtures (tests/fixtures/ota/release/) and a
signature is 64 bytes of a test's own. The cross test (IM4) gives the stand-in's image to twinctl's `push --statement` through
tests/test_sdv_cloud.py's rig and its stand-in for the CLI and for docker: no AWS call, no credential, documentation values only.

What is held here, by number (each numbered test is named test_<number>_...)
  im1 the build directory holds exactly the statement file, the statement.sig beside it (their bytes) and the two-line build file
  im2 a statement.sig missing, not 64 bytes or no regular file, and a statement out of its format or not in its canonical
      encoding (which the push refuses), are refused: nothing built
  im3 a build directory inside a git work tree (a parent holding a .git directory, and one holding a .git file), inside the repo,
      not empty, or absent, is refused: nothing built
  im4 the cross test: the image `image` builds passes `twinctl push --statement`'s proof and is pushed; one holding a third file
      fails it
  im5 docker's argv: build --platform linux/arm64 --no-cache --provenance=false --sbom=false -q -t sdv-statement:<rel|test>-<NNNN>
      and the directory, no --build-arg; a docker that fails or prints no image ID is refused, and the build directory keeps
      its three files
  im6 what is printed: the image ID, the local name and the statement's and the signature's sha256, and nothing else

Does not demonstrate: what WSL's Docker stores (one platform, no attestation: a real push would show it), that the statement
verifies (the updater's check on the board), or any timing.
"""
from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

import test_sdv_cloud as tc
import test_sdv_cloud_select as ts

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
OTA_DIR = REPO / "sdv" / "ota"
FIX = HERE / "fixtures" / "ota" / "release"
RELEASE = json.loads((FIX / "statement.canonical.json").read_bytes())             # sequence 7, a release
TEST_STATEMENT = json.loads((FIX / "statement-test.json").read_bytes())             # sequence 1, a test statement
SIG = ts.SIG
BUILD_FILE = b"FROM scratch\nCOPY statement.json statement.sig /\n"

# docker's stand-in: argv to docker.jsonl; `build` reads the build directory's Dockerfile (FROM scratch, then COPY, ENTRYPOINT and
# CMD only), makes one layer per COPY from the directory's files (`COPY . /` takes them all), a config of the --platform given
# with any Entrypoint or Cmd, and a manifest; stores the blobs and the -t names under the manifest's digest in images.json, and
# prints that digest, as `docker build -q` prints an image ID. STUB_DOCKER_SAY replaces what it prints; STUB_DOCKER_FAIL fails it.
STUB_DOCKER = r'''
import base64, hashlib, io, json, os, sys, tarfile
from pathlib import Path
d = Path(os.environ["STUB_DOCKER_DIR"])
argv = sys.argv[1:]
with open(str(d / "docker.jsonl"), "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
if os.environ.get("STUB_DOCKER_FAIL"):
    sys.stderr.write("ERROR: the stand-in was told to fail\n")
    sys.exit(1)
if argv[:1] != ["build"]:
    sys.stderr.write("the stand-in models docker build only\n")
    sys.exit(1)
words = argv[1:]
ctx = Path(words[-1])
platform, names, i = "linux/amd64", [], 0
while i < len(words) - 1:
    if words[i] == "--platform":
        platform = words[i + 1]
        i += 1
    elif words[i] == "-t":
        names.append(words[i + 1])
        i += 1
    i += 1
lines = [x.strip() for x in (ctx / "Dockerfile").read_text(encoding="utf-8").split("\n") if x.strip()]
if lines[:1] != ["FROM scratch"]:
    sys.stderr.write("the stand-in models FROM scratch only\n")
    sys.exit(1)
tars, conf = [], {}
for line in lines[1:]:
    word, _sp, rest = line.partition(" ")
    if word == "COPY":
        parts = rest.split()
        files = sorted(p.name for p in ctx.iterdir()) if parts[:-1] == ["."] else parts[:-1]
        out = io.BytesIO()
        with tarfile.open(fileobj=out, mode="w") as tf:
            for name in files:
                data = (ctx / name).read_bytes()
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        tars.append(out.getvalue())
    elif word in ("ENTRYPOINT", "CMD"):
        conf["Entrypoint" if word == "ENTRYPOINT" else "Cmd"] = json.loads(rest)
    else:
        sys.stderr.write("the stand-in models COPY, ENTRYPOINT and CMD only\n")
        sys.exit(1)
os_name, arch = platform.split("/")
lds = ["sha256:" + hashlib.sha256(t).hexdigest() for t in tars]
config = json.dumps({"architecture": arch, "os": os_name, "config": conf, "rootfs": {"type": "layers", "diff_ids": lds}},
                    sort_keys=True).encode()
cfg = "sha256:" + hashlib.sha256(config).hexdigest()
manifest = json.dumps({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                       "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cfg, "size": len(config)},
                       "layers": [{"mediaType": "application/vnd.oci.image.layer.v1.tar", "digest": ld, "size": len(t)}
                                  for ld, t in zip(lds, tars)]}, sort_keys=True).encode()
store = "sha256:" + hashlib.sha256(manifest).hexdigest()
p = d / "images.json"
images = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
images[store] = {"names": names, "blobs": {k: base64.b64encode(v).decode("ascii")
                                           for k, v in [(cfg, config), (store, manifest)] + list(zip(lds, tars))}}
p.write_text(json.dumps(images), encoding="utf-8")
sys.stdout.write(os.environ.get("STUB_DOCKER_SAY", store) + "\n")
'''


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
def signer() -> Any:
    return _import("sign_release")


class Bench:
    """A signed directory (the statement and the statement.sig beside it), an empty build directory, and docker's stand-in."""

    def __init__(self, base: Path, monkeypatch: pytest.MonkeyPatch, statement: Optional[Dict[str, Any]] = None) -> None:
        self.base = base
        self.signed = base / "signed"
        self.out = base / "build"
        self.stub_dir = base / "docker"
        for d in (self.signed, self.out, self.stub_dir):
            d.mkdir(parents=True)
        self.data = ts.canonical(RELEASE if statement is None else statement)
        self.statement = self.signed / "statement.json"
        self.statement.write_bytes(self.data)
        (self.signed / "statement.sig").write_bytes(SIG)
        stub = base / "docker_stub.py"
        stub.write_text(STUB_DOCKER, encoding="utf-8")
        self.docker = shlex.join([sys.executable, str(stub)])
        monkeypatch.setenv("STUB_DOCKER_DIR", str(self.stub_dir))
        monkeypatch.delenv("STUB_DOCKER_FAIL", raising=False)
        monkeypatch.delenv("STUB_DOCKER_SAY", raising=False)

    def argv(self, out: Optional[Path] = None) -> List[str]:
        return ["image", "--statement", str(self.statement), "--out-dir", str(self.out if out is None else out), "--docker", self.docker]

    def calls(self) -> List[List[str]]:
        p = self.stub_dir / "docker.jsonl"
        return [json.loads(x) for x in p.read_text(encoding="utf-8").split("\n") if x.strip()] if p.is_file() else []

    def images(self) -> Dict[str, Any]:
        p = self.stub_dir / "images.json"
        return dict(json.loads(p.read_text(encoding="utf-8"))) if p.is_file() else {}


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Bench:
    return Bench(tmp_path, monkeypatch)


def run(signer: Any, argv: List[str], capsys: pytest.CaptureFixture[str]) -> Tuple[int, str, str]:
    rc = signer.main(argv)
    got = capsys.readouterr()
    return rc, got.out, got.err


# ================================================================================================= im1, im6: the directory and the print

def test_im1_the_build_directory_holds_exactly_the_two_files_and_the_build_file(signer: Any, bench: Bench,
                                                                                capsys: pytest.CaptureFixture[str]) -> None:
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 0, err
    assert sorted(os.listdir(str(bench.out))) == ["Dockerfile", "statement.json", "statement.sig"]
    assert (bench.out / "statement.json").read_bytes() == bench.data and (bench.out / "statement.sig").read_bytes() == SIG
    assert (bench.out / "Dockerfile").read_bytes() == BUILD_FILE
    assert len(bench.calls()) == 1


@pytest.mark.parametrize("statement,name", [(RELEASE, "sdv-statement:rel-0007"), (TEST_STATEMENT, "sdv-statement:test-0001"),
                                            (dict(RELEASE, sequence=12345), "sdv-statement:rel-12345")], ids=["release", "test", "five"])
def test_im6_it_prints_the_image_id_the_local_name_and_the_two_sha256_and_nothing_else(signer: Any, tmp_path: Path,
                                                                                       monkeypatch: pytest.MonkeyPatch,
                                                                                       capsys: pytest.CaptureFixture[str],
                                                                                       statement: Dict[str, Any], name: str) -> None:
    b = Bench(tmp_path, monkeypatch, statement)
    rc, out, err = run(signer, b.argv(), capsys)
    assert rc == 0 and err == "", err
    (store,) = list(b.images())
    assert out.split("\n") == ["image ID: " + store, "local name: " + name, "statement sha256: " + hashlib.sha256(b.data).hexdigest(),
                               "signature sha256: " + hashlib.sha256(SIG).hexdigest(), ""]


def test_im6_the_function_gives_the_same_four_values(signer: Any, bench: Bench) -> None:
    got = signer.image(bench.statement, bench.out, docker=bench.docker)
    (store,) = list(bench.images())
    assert got == (store, "sdv-statement:rel-0007", hashlib.sha256(bench.data).hexdigest(), hashlib.sha256(SIG).hexdigest())


# ================================================================================================= im2: the signature and the statement

@pytest.mark.parametrize("case", ["missing", "short", "long", "empty", "directory", "symlink"])
def test_im2_a_signature_missing_or_not_64_bytes_is_refused_and_nothing_is_built(signer: Any, bench: Bench, case: str,
                                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    sig = bench.signed / "statement.sig"
    sig.unlink()
    if case == "short":
        sig.write_bytes(SIG[:63])
    elif case == "long":
        sig.write_bytes(SIG + b"\0")
    elif case == "empty":
        sig.write_bytes(b"")
    elif case == "directory":
        sig.mkdir()
    elif case == "symlink":
        real = bench.base / "real.sig"
        real.write_bytes(SIG)
        sig.symlink_to(real)
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 2 and out == "" and err.startswith("refused: ") and "statement.sig" in err, err
    assert bench.calls() == [] and os.listdir(str(bench.out)) == []


@pytest.mark.parametrize("data", [b"{}", b"not json", ts.canonical(dict(RELEASE, sequence=0)), ts.canonical(dict(RELEASE, image_id="sha256:1")),
                                  b"", ts.canonical(dict(RELEASE, arch="amd64")), ts.canonical(dict(RELEASE, statement="other/1")),
                                  b"[1]"], ids=["empty-object", "not-json", "sequence-0", "image-id-form", "empty-file", "arch", "format", "array"])
def test_im2_a_statement_out_of_its_format_is_refused_and_nothing_is_built(signer: Any, bench: Bench, data: bytes,
                                                                          capsys: pytest.CaptureFixture[str]) -> None:
    bench.statement.write_bytes(data)
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 2 and out == "" and err.startswith("refused: "), err
    assert bench.calls() == [] and os.listdir(str(bench.out)) == []


@pytest.mark.parametrize("data", [json.dumps(RELEASE, indent=1, sort_keys=True).encode("ascii"), ts.canonical(RELEASE) + b"\n",
                                  json.dumps(dict(reversed(list(RELEASE.items()))), separators=(",", ":")).encode("ascii"),
                                  b" " + ts.canonical(RELEASE)], ids=["pretty", "newline", "keys-unsorted", "space-before"])
def test_im2_a_statement_not_in_its_canonical_encoding_is_refused_and_nothing_is_built(signer: Any, bench: Bench, data: bytes,
                                                                                      capsys: pytest.CaptureFixture[str]) -> None:
    """The push refuses such a file (read_statement: the canonical encoding release.py signs), so image builds none from it."""
    bench.statement.write_bytes(data)
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 2 and out == "" and err.startswith("refused: ") and "canonical" in err, err
    assert bench.calls() == [] and os.listdir(str(bench.out)) == []


def test_im2_a_statement_that_is_not_there_is_refused(signer: Any, bench: Bench, capsys: pytest.CaptureFixture[str]) -> None:
    bench.statement.unlink()
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 2 and out == "" and err.startswith("refused: ") and bench.calls() == []


# ================================================================================================= im3: the build directory

@pytest.mark.parametrize("case", ["git-directory-above", "git-file-above", "git-in-the-directory", "not-empty",
                                  "a-subdirectory", "absent", "a-file", "the-repo"])
def test_im3_a_build_directory_in_a_work_tree_not_empty_or_absent_is_refused_and_nothing_is_built(signer: Any, bench: Bench, case: str,
                                                                                                 capsys: pytest.CaptureFixture[str]) -> None:
    out = bench.out
    if case == "git-directory-above":
        top = bench.base / "wt"
        (top / ".git").mkdir(parents=True)
        out = top / "a" / "build"
        out.mkdir(parents=True)
    elif case == "git-file-above":
        top = bench.base / "wt"
        top.mkdir()
        (top / ".git").write_text("gitdir: /nowhere/.git/worktrees/wt\n", encoding="ascii")      # a linked worktree's .git file
        out = top / "build"
        out.mkdir()
    elif case == "git-in-the-directory":
        (out / ".git").write_text("gitdir: /nowhere\n", encoding="ascii")
    elif case == "not-empty":
        (out / "ledger.jsonl").write_bytes(b"{}\n")
    elif case == "a-subdirectory":
        (out / "empty").mkdir()
    elif case == "absent":
        out = bench.base / "nowhere"
    elif case == "a-file":
        out = bench.base / "a-file"
        out.write_bytes(b"")
    else:
        out = REPO / "tests"
    before = sorted(os.listdir(str(out))) if out.is_dir() else None
    rc, said, err = run(signer, bench.argv(out), capsys)
    assert rc == 2 and said == "" and err.startswith("refused: "), err
    assert bench.calls() == []
    assert (sorted(os.listdir(str(out))) if out.is_dir() else None) == before


# ================================================================================================= im5: docker's argv

@pytest.mark.parametrize("statement,name", [(RELEASE, "sdv-statement:rel-0007"), (TEST_STATEMENT, "sdv-statement:test-0001")],
                         ids=["release", "test"])
def test_im5_the_build_is_for_linux_arm64_with_no_attestation_no_cache_and_its_local_name(signer: Any, tmp_path: Path,
                                                                                          monkeypatch: pytest.MonkeyPatch,
                                                                                          capsys: pytest.CaptureFixture[str],
                                                                                          statement: Dict[str, Any], name: str) -> None:
    b = Bench(tmp_path, monkeypatch, statement)
    rc, _out, err = run(signer, b.argv(), capsys)
    assert rc == 0, err
    assert b.calls() == [["build", "--platform", "linux/arm64", "--no-cache", "--provenance=false", "--sbom=false", "-q", "-t", name,
                          str(b.out)]]
    assert not any(a.startswith("--build-arg") for a in b.calls()[0])
    (image,) = b.images().values()
    assert image["names"] == [name]


@pytest.mark.parametrize("env,said", [({"STUB_DOCKER_FAIL": "1"}, "exited 1"), ({"STUB_DOCKER_SAY": "Successfully built"}, "no image ID"),
                                      ({"STUB_DOCKER_SAY": "sha256:" + "A" * 64}, "no image ID"),
                                      ({"STUB_DOCKER_SAY": "sha256:" + "a" * 64 + " sha256:" + "b" * 64}, "no image ID")],
                         ids=["fails", "words", "upper", "two-ids"])
def test_im5_a_docker_that_fails_or_prints_no_image_id_is_refused(signer: Any, bench: Bench, monkeypatch: pytest.MonkeyPatch,
                                                                 capsys: pytest.CaptureFixture[str], env: Dict[str, str], said: str) -> None:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    rc, out, err = run(signer, bench.argv(), capsys)
    assert rc == 2 and out == "" and err.startswith("refused: ") and said in err, err
    assert sorted(os.listdir(str(bench.out))) == ["Dockerfile", "statement.json", "statement.sig"]
    assert "the build directory keeps its three files" in err, err


@pytest.mark.parametrize("docker", ["", "   ", "'unclosed"], ids=["empty", "blank", "unclosed"])
def test_im5_a_docker_prefix_that_names_no_command_is_refused(signer: Any, bench: Bench, capsys: pytest.CaptureFixture[str],
                                                             docker: str) -> None:
    rc, out, err = run(signer, bench.argv()[:-1] + [docker], capsys)
    assert rc == 2 and out == "" and err.startswith("refused: ") and bench.calls() == [] and os.listdir(str(bench.out)) == []


def test_im5_the_build_file_and_the_name_follow_twinctls_statement_tag(signer: Any) -> None:
    assert signer.IMAGE_NAME == "sdv-statement" and signer.BUILD_FILE == "Dockerfile" and signer.BUILD_TEXT == BUILD_FILE
    for st in (RELEASE, TEST_STATEMENT, dict(RELEASE, sequence=2 ** 53 - 1)):
        assert signer.image_tag(st) == tc.TW.statement_tag(st)


# ================================================================================================= im4: the cross test

@pytest.fixture(scope="module")
def made(tmp_path_factory: pytest.TempPathFactory) -> tc.Rig:
    rig = tc.with_keys(tc.Rig(tmp_path_factory.mktemp("made") / "twin").start(), pull=False)
    rig.run("plan", "--no-cli", expect=0)
    for step in ("ecr-repository", "ecr-lifecycle", "ota-repositories", "ota-lifecycle"):
        rig.go("apply", step)
    return rig


@pytest.fixture
def ota(tmp_path: Path, made: tc.Rig) -> tc.Rig:
    return tc.with_keys(made.copy(tmp_path / "ota"), pull=False)


def to_the_rig(rig: tc.Rig, store: str, image: Dict[str, Any]) -> None:
    """The stand-in's built image into twinctl's docker stand-in: its blobs for `save`, its -t names for `image inspect`."""
    rig.edit(lambda a: a.update(docker_images={store: image["blobs"]}, docker_names={store: list(image["names"])}))


def test_im4_the_image_image_builds_passes_push_statements_proof_and_is_pushed(signer: Any, tmp_path: Path,
                                                                              monkeypatch: pytest.MonkeyPatch, ota: tc.Rig,
                                                                              capsys: pytest.CaptureFixture[str]) -> None:
    b = Bench(tmp_path / "bench", monkeypatch)
    rc, _out, err = run(signer, b.argv(), capsys)
    assert rc == 0, err
    ((store, image),) = b.images().items()
    to_the_rig(ota, store, image)
    ts.push_statement(ota, b.statement, store, expect=0)
    record = ts.state_of(ota)["pushes"]["sdv-twin/releases:rel-0007"]
    assert record["status"] == "pushed" and record["statement_sha256"] == hashlib.sha256(b.data).hexdigest()
    assert ota.account()["repositories"]["sdv-twin/releases"]["images"] == [{"imageDigest": store, "imageTags": ["rel-0007"]}]
    cfg = json.loads(base64.b64decode(image["blobs"][store]))["config"]["digest"]
    config = json.loads(base64.b64decode(image["blobs"][cfg]))
    assert config["architecture"] == "arm64" and config["os"] == "linux" and config["config"] == {}


@pytest.mark.parametrize("build,refusal", [
    (b"FROM scratch\nCOPY statement.json statement.sig ledger.jsonl /\n", "statement-image-unreadable"),
    (b"FROM scratch\nCOPY . /\n", "statement-image-unreadable"),
    (BUILD_FILE + b'ENTRYPOINT ["/statement.json"]\n', "statement-image-runnable"),
    (BUILD_FILE + b'CMD ["x"]\n', "statement-image-runnable"),
], ids=["a-third-file", "the-whole-directory", "an-entrypoint", "a-cmd"])
def test_im4_an_image_holding_a_third_file_or_runnable_fails_the_proof(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ota: tc.Rig,
                                                                       build: bytes, refusal: str) -> None:
    """The stand-in builds by hand what `image` never writes: the same proof refuses it."""
    b = Bench(tmp_path / "bench", monkeypatch)
    for name, data in (("statement.json", b.data), ("statement.sig", SIG), ("ledger.jsonl", b"{}\n"), ("Dockerfile", build)):
        (b.out / name).write_bytes(data)
    done = subprocess.run(shlex.split(b.docker) + ["build", "--platform", "linux/arm64", "-q", "-t", "sdv-statement:rel-0007", str(b.out)],
                          stdout=subprocess.PIPE, timeout=120)
    assert done.returncode == 0
    ((store, image),) = b.images().items()
    to_the_rig(ota, store, image)
    ran = ts.push_statement(ota, b.statement, store, expect=1)
    assert "refused: %s:" % refusal in ran.err and ota.account()["repositories"]["sdv-twin/releases"]["images"] == []


def test_im4_an_unnamed_or_amd64_image_fails_the_push(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ota: tc.Rig) -> None:
    for platform, names, refusal in (("linux/amd64", ["-t", "sdv-statement:rel-0007"], "image-not-the-arch"),
                                     ("linux/arm64", [], "push-image-unnamed")):
        b = Bench(tmp_path / platform.replace("/", "-") / str(len(names)), monkeypatch)
        for name, data in (("statement.json", b.data), ("statement.sig", SIG), ("Dockerfile", BUILD_FILE)):
            (b.out / name).write_bytes(data)
        subprocess.run(shlex.split(b.docker) + ["build", "--platform", platform, "-q"] + names + [str(b.out)], stdout=subprocess.PIPE,
                       timeout=120, check=True)
        ((store, image),) = b.images().items()
        to_the_rig(ota, store, image)
        ran = ts.push_statement(ota, b.statement, store, expect=1)
        assert "refused: %s:" % refusal in ran.err, ran.err


def test_im_the_docstring_and_help_name_the_image_subcommand(signer: Any, capsys: pytest.CaptureFixture[str]) -> None:
    doc = " ".join(str(signer.__doc__).split())
    for word in ("sign_release.py image --statement S --out-dir DIR [--docker PREFIX]", "FROM scratch", "linux/arm64",
                 "--provenance=false --sbom=false", "sdv-statement:<rel|test>-<NNNN>", "no key and no ledger"):
        assert word in doc, word
    assert "canonical encoding" in doc
    assert "the directory keeps its three files (empty it before the next run)" in " ".join(str(signer.image.__doc__).split())
    with pytest.raises(SystemExit):
        signer.main(["image", "--help"])
    assert "--out-dir" in capsys.readouterr().out
