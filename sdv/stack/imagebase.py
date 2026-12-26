"""imagebase.py -- what two image builders share about the Autoware base (images.json's autoware2 entry): the base in the
image store, its toolchain as read in a container of it, and the docker calls around them. sdv/ctlcpp/build_image.py and
sdv/scenenode/build_image.py load it by its file. Nothing here is staged into an image.

Standard library only. Does not demonstrate: that an image builds.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, Optional

IMAGES_FILE = Path(__file__).resolve().parent / "images.json"
BASE_REPO = "ghcr.io/autowarefoundation/autoware"
BASE_ENTRY = "autoware2"                    # images.json's entry of the base: Autoware 2.1.0
PROBE_SH = r"""
g++ --version | head -1
cmake --version | head -1
python3 -c 'import importlib.metadata as m; print("colcon-core " + m.version("colcon-core"))'
if [ -d /usr/src/googletest ] && [ -d /opt/ros/jazzy/share/ament_cmake_gtest ]; then echo gtest yes; else echo gtest no; fi
"""


class BuildError(RuntimeError):
    pass


def load_images() -> Dict[str, Any]:
    return json.loads(IMAGES_FILE.read_text(encoding="utf-8"))


def docker(*args: str, timeout: float = 120) -> str:
    p = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise BuildError("docker %s: exit %d: %s" % (" ".join(args[:2]), p.returncode, (p.stderr or p.stdout).strip()[-3000:]))
    return p.stdout.strip()


def check_base(images: Dict[str, Any], arch: str = "amd64") -> str:
    """The base's ID in the store (images.json's autoware2 index digest, or for arm64 that member's own manifest digest); absent,
    refused: nothing is pulled."""
    if arch != "amd64":
        ref = "%s@%s" % (BASE_REPO, images[BASE_ENTRY][arch]["manifest_digest"])
        p = subprocess.run(["docker", "image", "inspect", "--platform", "linux/" + arch, "--format", "{{.Architecture}}", ref],
                           capture_output=True, text=True, timeout=60)
        if p.returncode != 0 or p.stdout.strip() != arch:
            raise BuildError("the base %s is not in the image store for %s: nothing is pulled" % (ref, arch))
        return ref
    want = images[BASE_ENTRY]["index_digest"]
    p = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", "%s@%s" % (BASE_REPO, want)],
                       capture_output=True, text=True, timeout=60)
    got = p.stdout.strip() if p.returncode == 0 else ""
    if got != want:
        raise BuildError("the base %s@%s is not in the image store (read %r): nothing is pulled" % (BASE_REPO, want, got))
    return got


def parse_probe(text: str) -> Dict[str, str]:
    """The probe's four lines: g++'s and cmake's first lines, colcon-core's version, gtest yes or no."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    if len(lines) != 4 or not lines[0].startswith("g++ ") or not lines[1].startswith("cmake version ") \
            or not lines[2].startswith("colcon-core ") or lines[3] not in ("gtest yes", "gtest no"):
        raise BuildError("the probe's output is not g++'s, cmake's and colcon's versions and gtest: %r" % text[-500:])
    m = re.search(r"(\d+)\.\d+\.\d+\s*$", lines[0])
    if m is None or int(m.group(1)) < 11:
        raise BuildError("g++ %r: the shortest float formatting needs GCC 11 or later" % lines[0])
    return {"gxx": lines[0], "cmake": lines[1][len("cmake version "):], "colcon": lines[2][len("colcon-core "):],
            "gtest": lines[3][len("gtest "):]}


def probe(base_id: str, run: Callable[..., str] = docker, arch: str = "amd64") -> Dict[str, str]:
    """The base's toolchain (PROBE_SH), read through run, a builder's docker. Another arch than the host's runs under its emulation."""
    of = [] if arch == "amd64" else ["--platform", "linux/" + arch]
    out = run("run", "--rm", "--pull=never", "--network=none", *of, "--entrypoint", "/bin/bash", base_id, "-c", PROBE_SH,
              timeout=180)
    return parse_probe(out)


def image_id(ref: str) -> Optional[str]:
    p = subprocess.run(["docker", "image", "inspect", "--format", "{{.Id}}", ref], capture_output=True, text=True, timeout=60)
    return p.stdout.strip() if p.returncode == 0 else None
