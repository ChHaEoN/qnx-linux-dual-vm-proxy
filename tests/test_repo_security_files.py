"""Two rules of the repo's own files.

- .gitignore, put into an empty repository, makes git ignore QNX images, private keys, certificates, environment files and
  AWS state wherever they lie, and does not ignore the example files or a source file.
- Every Dockerfile in the tree starts each stage from an image named by its digest, from nothing, or from an earlier stage.
  The two templates of the drill take their base as a value; what is put there is their builder's to check.

Does not demonstrate: that a file added with `git add -f`, or under another name, is caught (tests/test_no_real_identifiers.py
reads the tracked files), or that a base image named by its digest is a good one.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
IGNORED = ("ifs-guest.bin", "images/qnx.img", "disk-qemu.vmdk", "a/b/disk-qemu.raw", "qnx800/target/libc.so.6", "qnx710/x", "output/ifs.x",
           "release.pem", "deep/down/device.key", "certs/ca.crt", "me.p12", "me.pfx", ".env", "sdv/.env.local", "connector.env",
           ".ec2-instance-id", ".ec2-run.json", ".aws/credentials")
KEPT = (".env.example", "sdv/connector/app.py", "docs/README.md", "sdv/cluster/cl_app.c")
TEMPLATES = {"sdv/drill/release.Dockerfile.in", "sdv/drill/v2.Dockerfile.in"}
BY_DIGEST = re.compile(r"[a-z0-9./_-]+(:[A-Za-z0-9._-]+)?@sha256:[0-9a-f]{64}")


def test_git_ignores_qnx_images_keys_and_environment_files(tmp_path):
    git = shutil.which("git")
    if git is None:
        pytest.skip("needs git")
    (tmp_path / ".gitignore").write_bytes((REPO / ".gitignore").read_bytes())
    subprocess.run([git, "init", "-q", str(tmp_path)], check=True, capture_output=True, timeout=60)
    r = subprocess.run([git, "-C", str(tmp_path), "-c", "core.excludesFile=", "check-ignore", "--stdin"], capture_output=True, timeout=60,
                       input="\n".join(IGNORED + KEPT).encode("ascii"))
    assert set(r.stdout.decode("ascii").split()) == set(IGNORED), r.stderr


def dockerfiles():
    return sorted(p for p in (REPO / "sdv").rglob("*Dockerfile*") if p.is_file() and p.suffix not in (".py", ".md"))


def test_every_dockerfile_starts_from_an_image_named_by_its_digest():
    files = dockerfiles()
    assert len(files) >= 15 and TEMPLATES <= {p.relative_to(REPO).as_posix() for p in files}
    for path in files:
        name = path.relative_to(REPO).as_posix()
        lines = [x.split() for x in path.read_text(encoding="utf-8").splitlines() if x.startswith("FROM ")]
        assert lines, name
        stages = {"scratch"}
        for words in lines:
            base = words[1]
            if name in TEMPLATES:
                assert base == "{base}", name
            elif base == "base-${TARGETARCH}":
                assert {"base-amd64", "base-arm64"} <= stages, name
            else:
                assert base in stages or BY_DIGEST.fullmatch(base), "%s: FROM %s" % (name, base)
            if len(words) == 4 and words[2] == "AS":
                stages.add(words[3])
