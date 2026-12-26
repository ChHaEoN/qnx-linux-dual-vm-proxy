"""CARLA 1.0's client image and server pin (sdv/carla10: Dockerfile, build_image.py, wheel.lock, README.md) and
images.json's entries for it (carla10, carla10client) and for its base (autoware2): SDV Phase 9's CARLA 1.0 switch (the
switch's specification, its 4.1, 4.2 and 4.3 and the client-image requirements) and the Autoware 2.x upgrade (the client
image rebuilt on Autoware 2.1.0; the 1.9.0 entry kept for every other image); the project's design
notes.

What is tested, and how. Docker, ROS, CARLA and the network are stand-ins in every test: nothing here builds an image,
creates or starts a container, copies a wheel out of an image or reads the CARLA image, the wheel or the base.

- The Dockerfile read as text: one FROM, the Autoware image by images.json's autoware2.amd64 manifest digest (never a
  tag); the project entrypoint sdv/aw/aw-entrypoint.sh copied in and the image's ENTRYPOINT; USER aw after every RUN; the
  wheel into a venv the system's /usr/bin/python3 makes with --system-site-packages (the base's ENV puts its own venv
  first on PATH), pip with --no-index --no-deps --require-hashes, and the one import check (1.0, from the venv); the three
  labels from build arguments; nothing copied in but the entrypoint, the lock and the wheel.
- wheel.lock's one pin: carla 1.0's cp312 wheel by the sha256 of the wheel inside the CARLA image (held once more in READ).
- images.json: autoware2 (Autoware 2.1.0 by its index and amd64 digests, the index digest the store's ID, no revision
  field), straight after the 1.9.0 entry autoware, which stays as it was, with the
  feeder's and the 0.10.0 interface's base labels on it; carla10 (the server: repo, release, trust on first use, the
  manifest digest, which is the store's ID, and the config digest, amd64 only) and carla10client (the rosvss shape, by
  ID, its labels this tree's, its base autoware2's amd64 manifest), both before zenoh, in no group the stack pulls,
  builds, bundles or scans; the Dockerfile, which no label covers, held to the sha256 of the text the pinned image was
  built from.
- build_image.py on stand-ins: `wheel` (the server by digest, docker create with --pull never under the script's own
  name, docker cp of the one wheel, docker rm whatever ended the create or the copy, a timeout and an interrupt included,
  by ID or by name, the sha256 the lock's, a failed copy leaving nothing, a folder in the repo refused, by its spelling or
  by file identity); `build` (refusals before docker runs, the argument pattern, the staged context, the host check, the
  config, the image the tag named before); the proof's argument vector and its judge; the proof's script run by proof()
  through a docker stand-in on a stand-in of the image's layout (a throwaway venv, stand-in carla, rclpy and messages).
- CI's mypy loop, licences.md's rows and the README (each file of the directory named, the never-compared sentence, no
  figure the results guard would question).

What this does NOT show: that the image builds or runs (the build is a run of its own), that the
image's layout is the stand-in's the proof's script is run on, that the client in it reaches a 1.0 server, that a project
tool mounted into it runs, how a real docker behaves on a timeout or an interrupt, or any timing.
"""
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tarfile
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
CARLA10 = REPO / "sdv" / "carla10"
DOCKERFILE = CARLA10 / "Dockerfile"
LOCK = CARLA10 / "wheel.lock"
README = CARLA10 / "README.md"
ENTRYPOINT = REPO / "sdv" / "aw" / "aw-entrypoint.sh"
TOOLING = REPO / ".github" / "workflows" / "tooling.yml"
LICENCES = REPO / "sdv" / "licences.md"
IMAGES = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))
SHA = re.compile(r"sha256:[0-9a-f]{64}")

# READ (the image identity and wheel pins): the server image as the first pull read it (by tag,
# trust on first use; a single-platform manifest with no index, so the store's ID is that digest), its config digest
# from a docker save stream, the pull's date, and the cp312 client wheel inside it.
READ = {
    "manifest_digest": "sha256:39681ed1eff895b6a813587285c51b687d7739ef8eeabcf51e38771d7b5b0263",
    "config_digest": "sha256:7931384478073bf90a3a762bb7ef5abad4e8faccb854e4947d2b129bb40eee48",
    "pulled": "2026-11-18",
}
WHEEL_FILE = "carla-1.0-cp312-cp312-linux_x86_64.whl"
WHEEL_SHA256 = "1e64ee929f942c218d5f580d19575d02730021e7177074fc6e31653b462eb7f6"
WHEEL_DIR_IN_SERVER = "/workspace/PythonAPI/carla/dist"
SERVER_REF = "carlasim/carla@" + READ["manifest_digest"]
VENV = "/opt/sdv-carla10/venv"
TAG = "sdv-carla10client:local"
# READ (registry metadata and the store, the reads that made the pin, 2026-11-27): Autoware 2.1.0's image, an OCI index
# with a linux/amd64 and a linux/arm64 member, the amd64 one pulled by the index digest, which is the store's ID.
AW2 = {"tag": "universe-jazzy-2.1.0", "release": "2.1.0",
       "index_digest": "sha256:56b7bb2cc3e7259857ba8ed07430598b7d599e6cd79ad6c29612abce08e0a3ba",
       "amd64": "sha256:968047ad83fb84afb4d7e20c4f9a4fa750fadaf36effb47e5806c807076757b2",
       "arm64": "sha256:119d5b1a08269b323753ea80a1a845f2b93fb047581365548fdf53148de6aa24", "pulled": "2026-11-27"}
AW19_AMD64 = "sha256:e656efed42f68444bca718163619f3f47c3250ced658e4b2477799fc5c967d7b"     # the 1.9.0 entry's amd64 manifest
LABEL_KEYS = ("sdv.carla10client.base_digest", "sdv.carla10client.sources_sha256", "sdv.carla10client.wheel_sha256")


def _load(name: str, path: Path) -> Any:
    """A module of the tree loaded by its file under a name of this module's own, no bytecode written."""
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec is not None and spec.loader is not None, path
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        sys.modules[name] = mod
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    finally:
        sys.dont_write_bytecode = saved
    return mod


def bi() -> Any:
    return _load("carla10_tests_build_image", CARLA10 / "build_image.py")


def _instructions(path: Path = DOCKERFILE) -> List[List[str]]:
    """The Dockerfile's instructions, comments dropped and continuation lines joined: [[KEYWORD, rest], ...]."""
    out: List[List[str]] = []
    pending = ""
    for line in path.read_text(encoding="utf-8").splitlines():
        if not pending and (not line.strip() or line.lstrip().startswith("#")):
            continue
        if line.rstrip().endswith("\\"):
            pending += line.rstrip()[:-1] + " "
            continue
        text = (pending + line).strip()
        pending = ""
        word, _, rest = text.partition(" ")
        out.append([word.upper(), rest.strip()])
    assert not pending, "the Dockerfile ends inside a continued line"
    return out


# =================================================================================================================
# The Dockerfile
# =================================================================================================================

def test_the_dockerfile_builds_from_the_autoware2_amd64_manifest_digest_never_a_tag():
    froms = [rest for word, rest in _instructions() if word == "FROM"]
    assert froms == ["ghcr.io/autowarefoundation/autoware@" + IMAGES["autoware2"]["amd64"]["manifest_digest"]], froms
    assert ":" not in froms[0].split("@", 1)[0].split("/", 1)[1], "a tag beside the digest: %s" % froms[0]
    assert froms[0].split("@", 1)[1] == AW2["amd64"] != AW19_AMD64
    assert bi().BASE_ENTRY == "autoware2"


def test_the_dockerfiles_words_name_the_2_1_0_base_and_its_venv_not_1_9_0s():
    """The base's Python is no longer pip-less: the 2.1.0 image's ENV puts /opt/autoware-venv first on PATH. The comments
    say what the base is, and the 1.9.0 base's words are gone."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "has no pip" not in text and "1.9.0" not in text and "0.52.0" not in text, "the 1.9.0 base's words"
    flat = " ".join(text.split())
    for words in ("Autoware's Jazzy 2.1.0 image", "images.json's autoware2.amd64.manifest_digest", "/opt/autoware-venv",
                  "/usr/bin/python3"):
        assert words in flat, words


def test_the_entrypoint_is_sdv_aws_script_copied_in_so_the_bases_never_runs():
    ins = _instructions()
    assert [rest for word, rest in ins if word == "ENTRYPOINT"] == ['["/sdv-aw/aw-entrypoint.sh"]']
    assert ["aw-entrypoint.sh", "/sdv-aw/aw-entrypoint.sh"] in [rest.split() for word, rest in ins if word == "COPY"]
    assert "chmod 0755 /sdv-aw/aw-entrypoint.sh" in " ".join(rest for word, rest in ins if word == "RUN")
    assert "/docker-entrypoint.sh" not in " ".join(rest for _w, rest in ins), "nothing names the base's entrypoint"
    assert bi().ENTRYPOINT_IN_IMAGE == "/sdv-aw/aw-entrypoint.sh" and bi().IMAGE_USER == "aw"
    assert "carla10" not in ENTRYPOINT.read_text(encoding="utf-8"), "the entrypoint is the Autoware images' one, unchanged"


def test_the_image_runs_as_aw_after_every_run():
    ins = _instructions()
    words = [w for w, _r in ins]
    users = [(i, rest) for i, (word, rest) in enumerate(ins) if word == "USER"]
    last_run = max(i for i, w in enumerate(words) if w == "RUN")
    assert users and all(rest == "aw" for _i, rest in users) and users[0][0] > last_run, users
    assert words.index("ENTRYPOINT") > users[-1][0]


def test_nothing_is_copied_in_but_the_entrypoint_the_lock_and_the_wheel():
    """The image carries the wheel's venv and the project entrypoint only: the lock and the wheel are mounted for the one RUN
    that installs them, so no layer holds them. Every project tool is mounted read-only from the export, so no COPY or ADD
    brings in a module, and a merge that changes one rebuilds nothing."""
    ins = _instructions()
    assert not [rest for word, rest in ins if word == "ADD"]
    copies = sorted(rest.split()[0] for word, rest in ins if word == "COPY")
    assert copies == ["aw-entrypoint.sh"], copies
    [run] = [rest for word, rest in ins if word == "RUN"]
    assert run.split()[0] == "--mount=type=bind,target=/tmp/sdv-carla10-wheel" and "--find-links /tmp/sdv-carla10-wheel/wheels" in run
    assert not [w for w, _r in ins if w in ("VOLUME", "EXPOSE", "ONBUILD", "HEALTHCHECK")]


def test_the_wheel_goes_into_a_venv_with_the_systems_site_packages_by_the_lock_and_no_index():
    runs = " ".join(rest for word, rest in _instructions() if word == "RUN")
    # by the system's interpreter by its path: the base's ENV puts /opt/autoware-venv/bin first, whose python3 a bare
    # `python3` would be
    assert " /usr/bin/python3 -m venv --system-site-packages %s " % VENV in " %s " % runs, runs
    m = re.search(r"%s/bin/pip install (.*?)-r (\S+)" % re.escape(VENV), runs)
    assert m is not None, runs
    flags = m.group(1).split()
    assert {"--no-index", "--no-deps", "--require-hashes"} <= set(flags), flags
    assert not [f for f in flags if f.startswith(("--index-url", "--extra-index-url", "-i", "--trusted-host"))], flags
    assert m.group(2).endswith("/wheel.lock") and bi().VENV == VENV
    assert "--find-links /tmp/sdv-carla10-wheel/wheels " in runs and "--mount=type=bind,target=/tmp/sdv-carla10-wheel " in runs


def test_the_build_imports_carla_once_and_fails_unless_it_is_1_0_from_the_venv():
    runs = [rest for word, rest in _instructions() if word == "RUN"]
    check = [r for r in runs if "import carla" in r]
    assert len(check) == 1, runs
    assert "%s/bin/python -c" % VENV in check[0]
    assert "assert v == '1.0'" in check[0] and "startswith('%s/')" % VENV in check[0], check[0]


def test_the_three_labels_come_from_build_arguments():
    ins = _instructions()
    args = {rest.split("=", 1)[0] for word, rest in ins if word == "ARG"}
    label = " ".join(rest for word, rest in ins if word == "LABEL")
    for key, arg in zip(LABEL_KEYS, ("SDV_BASE_DIGEST", "SDV_SOURCES_SHA256", "SDV_WHEEL_SHA256")):
        assert arg in args and '%s="${%s}"' % (key, arg) in label, (key, label)
    assert bi().LABEL_KEYS == LABEL_KEYS
    assert 'org.opencontainers.image.title="sdv-carla10client"' in label


def test_the_environment_writes_no_bytecode_and_prints_unbuffered():
    envs = " ".join(rest for word, rest in _instructions() if word == "ENV")
    for kv in ("PYTHONDONTWRITEBYTECODE=1", "PYTHONUNBUFFERED=1"):
        assert re.search(r"(^|\s)%s(\s|$)" % kv, envs), (kv, envs)


# =================================================================================================================
# wheel.lock
# =================================================================================================================

def test_the_lock_holds_one_pin_the_cp312_wheel_by_its_sha256():
    text = LOCK.read_text(encoding="ascii")
    pins = re.findall(r"^([a-z0-9-]+)==(\S+) \\\n\s+--hash=sha256:([0-9a-f]{64})\n\s+# (\S+\.whl)$", text, re.M)
    assert pins == [("carla", "1.0", WHEEL_SHA256, WHEEL_FILE)], pins
    assert len(re.findall(r"^[a-z0-9-]+==", text, re.M)) == 1 and text.count("--hash=") == 1
    assert bi().read_lock() == {"name": "carla", "version": "1.0", "sha256": WHEEL_SHA256, "file": WHEEL_FILE}
    assert bi().LOCK_REL == "sdv/carla10/wheel.lock" and bi().WHEEL_VERSION == "1.0"
    assert WHEEL_DIR_IN_SERVER in text and bi().WHEEL_DIR_IN_SERVER == WHEEL_DIR_IN_SERVER


def test_no_wheel_is_kept_in_the_tree():
    """The wheel is taken from the CARLA image on the PC each time; the tree holds its sha256 only. The whole tree is
    searched: .gitignore's *.whl keeps a wheel out of a plain git add, not out of the tree, and git add -f still stages
    it."""
    found: List[str] = []
    for root, dirs, files in os.walk(REPO):
        dirs[:] = [d for d in dirs if d not in (".git", ".mypy_cache", ".ruff_cache", ".pytest_cache", "__pycache__")]
        found += [os.path.join(root, f) for f in files if f.endswith(".whl")]
    assert found == []
    assert "*.whl" in (REPO / ".gitignore").read_text(encoding="utf-8").splitlines()


# =================================================================================================================
# images.json's two entries
# =================================================================================================================

def test_the_carla10_entry_pins_the_server_by_its_manifest_and_config_digests_amd64_only():
    e = IMAGES["carla10"]
    assert set(e) == {"about", "repo", "release", "trust", "amd64", "entrypoint"}, set(e)
    assert (e["repo"], e["release"], e["trust"]) == ("carlasim/carla", "1.0", "first-use")
    a = e["amd64"]
    assert set(a) == {"manifest_digest", "config_digest", "image_id", "store", "pulled"}, set(a)
    assert a["manifest_digest"] == READ["manifest_digest"] == a["image_id"], "no index: the store's ID is the manifest digest"
    assert a["config_digest"] == READ["config_digest"] != a["manifest_digest"]
    assert (a["store"], a["pulled"]) == ("containerd", READ["pulled"])
    assert "CarlaUnreal.sh" in e["entrypoint"] and "carla" in e["entrypoint"]
    assert bi().server_ref(IMAGES) == SERVER_REF


def test_the_carla10_entry_says_it_is_run_by_digest_and_never_bundled_or_pushed():
    about = IMAGES["carla10"]["about"]
    for words in ("--pull never --platform linux/amd64", "trust on first use", "config digest", "never pulls, bundles, deploys, "
                  "scans or pushes it", "nothing of QNX", "sdv/carla10/wheel.lock"):
        assert words in about, words


def test_the_carla10client_entry_is_the_rosvss_shape_amd64_only_run_by_id_and_its_labels_are_this_trees():
    e = IMAGES["carla10client"]
    assert set(e) == {"about", "amd64", "labels"}, set(e)
    pin = e["amd64"]
    assert set(pin) == {"id", "config_digest", "tag", "lock"}
    assert SHA.fullmatch(pin["id"]) and SHA.fullmatch(pin["config_digest"]) and pin["id"] != pin["config_digest"], "run by ID"
    assert pin["tag"] == TAG == bi().TAG and pin["lock"] == "sdv/carla10/wheel.lock"
    # the 1.9.0-built image: the re-pin names a new image, not that one
    assert pin["id"] != "sha256:015f26151ed11b835fc9c158cc2b5b7b5aced35acceae1f673aff5e9b764bb4e"
    assert pin["config_digest"] != "sha256:b61ca6fbd1d9953f46957afb1d5ed68004c91320c5c22594ffba79c3546ba65b"
    lbl = e["labels"]
    assert set(lbl) == set(LABEL_KEYS)
    assert lbl["sdv.carla10client.base_digest"] == IMAGES["autoware2"]["amd64"]["manifest_digest"] == AW2["amd64"]
    assert lbl["sdv.carla10client.wheel_sha256"] == WHEEL_SHA256
    assert lbl["sdv.carla10client.sources_sha256"] == bi().sources_sha256(), "a changed staged source needs a rebuild and a re-pin"
    assert bi().labels(IMAGES) == lbl
    assert "never pushed" in e["about"] and "the stack never starts it" in e["about"] and "mounted read-only" in e["about"]
    assert "built FROM the autoware2 entry's amd64 manifest digest" in e["about"], "the about names the base it was built on"
    # what the tree holds of the image built before it on 1.9.0: the exports before this one pin it. Whether this PC's
    # store still holds it, and under which tag, is the store's state, not the tree's
    assert "the exports before this one pin" in e["about"] and "pre-u2a" not in json.dumps(IMAGES), e["about"]


def test_the_two_entries_stand_before_zenoh_which_stays_the_last_key():
    keys = list(IMAGES)
    assert keys[-4:] == ["carlaif", "carla10", "carla10client", "zenoh"], keys


def test_the_autoware2_entry_pins_2_1_0_by_its_index_and_amd64_digests_the_index_digest_the_stores_id():
    """The 1.9.0 entry's shape, by the registry and store reads that made the pin: an OCI index whose digest is the
    store's ID, the amd64 member pulled, the arm64 member pulled for the C++ build image, the first pull
    by digest. No revision field: the image carries no revision label, as the 1.9.0 one does not."""
    e, old = IMAGES["autoware2"], IMAGES["autoware"]
    assert set(e) == {"about", "repo", "tag", "release", "trust", "index_digest", "amd64", "arm64", "entrypoint"}, set(e)
    assert "revision" not in e and set(e) == set(old)
    assert (e["repo"], e["tag"], e["release"], e["trust"]) == (old["repo"], AW2["tag"], AW2["release"], "first-use")
    assert e["index_digest"] == AW2["index_digest"]
    assert e["amd64"] == {"manifest_digest": AW2["amd64"], "image_id": AW2["index_digest"], "store": "containerd",
                          "pulled": AW2["pulled"]}, e["amd64"]
    assert e["arm64"] == {"manifest_digest": AW2["arm64"], "pulled": "2026-12-12"}, e["arm64"]   # the C++ base's build image
    assert e["entrypoint"] == old["entrypoint"] == "never run (2.12)"
    for words in ("release 2.1.0", "by its index digest", "the image ID is the index digest", "no revision label",
                  "/opt/autoware-venv", "(carla10client)", "(ctlcpp)", "the autoware entry", "(cppbuild)"):
        assert words in e["about"], words


def test_the_autoware2_entry_stands_straight_after_the_1_9_0_entry_before_carlaif():
    keys = list(IMAGES)
    assert keys.index("autoware2") == keys.index("autoware") + 1 < keys.index("carlaif"), keys
    assert keys.index("ctlcpp") + 1 == keys.index("carlaif"), "the entries after it keep their order"


# The 1.9.0 entry's bytes in images.json as they stood before the upgrade (its lines, from `  "autoware": {` to its closing
# `  },` and the line end): every path but the CARLA 1.0 one keeps it.
AW19_ENTRY_SHA256 = "f05b06a26eb45435d1e5a95d6054373c9d4fc8f559529040f5c2ea63babead36"


def test_the_1_9_0_entry_byte_for_byte_and_the_feeder_and_the_0_10_0_interface_keep_it_as_their_base():
    raw = (REPO / "sdv" / "stack" / "images.json").read_bytes()
    start = raw.index(b'\n  "autoware": {\n') + 1
    block = raw[start:raw.index(b"\n  },\n", start) + len(b"\n  },\n")]
    assert hashlib.sha256(block).hexdigest() == AW19_ENTRY_SHA256, "the 1.9.0 entry changed: %r" % block[:200]
    e = IMAGES["autoware"]
    assert (e["tag"], e["amd64"]["manifest_digest"]) == ("universe-jazzy-1.9.0", AW19_AMD64)
    for entry in ("rosvss", "carlaif"):
        assert IMAGES[entry]["labels"]["sdv.%s.base_digest" % entry] == AW19_AMD64, entry


def test_the_two_entries_are_in_no_group_the_stack_pulls_builds_bundles_or_scans_and_nothing_there_reads_them():
    for group in ("upstream", "local", "base", "test_only", "connector", "bridge"):
        assert "carla10" not in IMAGES[group] and "carla10client" not in IMAGES[group], group
    readers = [REPO / "sdv" / "stack" / f for f in ("stack.py", "bundle.py", "step3.py")] + [
        REPO / "sdv" / "arm64" / "arm64.py", REPO / "sdv" / "bridge" / "build_image.py",
        REPO / "orin-native" / "gpu-concurrency" / "vss_setup.py"]
    for f in readers:
        assert not ENTRY_KEY.search(f.read_text(encoding="utf-8")), f


# The two entries' keys as a reader names them, quoted; the run type carla10-autoware and sdv/carla10/'s module paths (the
# stack's log-name tables and its encoder module list) name neither.
ENTRY_KEY = re.compile(r"""["'](carla10|carla10client)["']""")


def test_the_entry_key_pattern_finds_a_reader_that_names_either_key_quoted_and_no_other_carla10_name(tmp_path):
    reader = tmp_path / "reader.py"
    for text in ('IMAGES["carla10"]["amd64"]', "images['carla10client']", "key = 'carla10'"):
        reader.write_text("%s\n" % text, encoding="utf-8")
        assert ENTRY_KEY.search(reader.read_text(encoding="utf-8")), text
    for text in ('RUN_TYPE = "carla10-autoware"', 'MOD = "sdv/carla10/encode10.py"', "carla10 = 1", '"carla10x"'):
        assert not ENTRY_KEY.search(text), text


# The Dockerfile's sha256 as the pinned image was built from it (the build record's dockerfile_sha256). No label covers the
# Dockerfile (the labels name the base, the staged project sources and the wheel), so its text is held here.
PINNED_DOCKERFILE_SHA256 = "30bcd78d239d3a0c26497f68a336d4d10370926e66c0443ce9c40c501ca0105e"


def test_the_dockerfile_is_the_text_the_pinned_image_was_built_from():
    got = hashlib.sha256(DOCKERFILE.read_bytes()).hexdigest()
    assert got == PINNED_DOCKERFILE_SHA256, (
        "sdv/carla10/Dockerfile is not the text the image pinned in images.json's carla10client entry was built from (sha256 "
        "%s): an edit needs a rebuild (sdv/carla10/build_image.py) and a re-pin, and PINNED_DOCKERFILE_SHA256 changed with "
        "them" % got)


def test_the_sources_digest_covers_the_entrypoint_and_the_lock():
    b = bi()
    assert b.PROJECT_SOURCES == ("sdv/aw/aw-entrypoint.sh", "sdv/carla10/wheel.lock")
    lines = "".join("%s  %s\n" % (hashlib.sha256((REPO / rel).read_bytes()).hexdigest(), rel) for rel in b.PROJECT_SOURCES)
    assert b.sources_sha256() == hashlib.sha256(lines.encode("ascii")).hexdigest()


# =================================================================================================================
# build_image.py on stand-ins
# =================================================================================================================

HOST = "format=1\nlo.flags=LOOPBACK,UP,LOWER_UP\nnet.core.rmem_max=1111111\nnet.ipv4.ipfrag_time=22\nnet.ipv4.ipfrag_high_thresh=3333333\n"
# (synthetic values: no reading of any host goes into a file of the tree)
PROJECT_CONFIG = {"User": "aw", "Entrypoint": ["/sdv-aw/aw-entrypoint.sh"]}
SYN_WHEEL = b"a synthetic 1.0 wheel"
CID = "c0" * 32


def _oci(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True).encode("utf-8")


def _save_stream(arch: str = "amd64", config_cfg: Any = None, labels: Optional[Dict[str, str]] = None, os_name: str = "linux"):
    cfg = dict(PROJECT_CONFIG if config_cfg is None else config_cfg)
    if labels is not None:
        cfg["Labels"] = labels
    config = _oci({"architecture": arch, "os": os_name, "config": cfg})
    cd = "sha256:" + hashlib.sha256(config).hexdigest()
    man = _oci({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": cd, "size": len(config)}, "layers": []})
    md = "sha256:" + hashlib.sha256(man).hexdigest()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf:
        for digest, data in ((md, man), (cd, config)):
            info = tarfile.TarInfo("blobs/sha256/" + digest.split(":", 1)[1])
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue(), md, cd


class _Popen:
    def __init__(self, data: bytes, rc: int = 0) -> None:
        self.stdout, self.stderr, self.rc = io.BytesIO(data), io.BytesIO(b""), rc

    def wait(self, timeout: Any = None) -> int:
        return self.rc

    def kill(self) -> None:
        pass


def _lock_text(pin: str, sha: str, wheel: str = WHEEL_FILE) -> str:
    return "# synthetic\n%s \\\n    --hash=sha256:%s\n    # %s\n" % (pin, sha, wheel)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    """build_image.py's seams replaced, on a synthetic wheel and lock: docker (every call kept; `build` tags the image the
    save stream holds and records the staged context, `image inspect` answers the base's and the server's store IDs, `run`
    prints the proof's lines, `create` makes a container under the name it is given and returns its ID, `cp` writes the
    synthetic wheel where it is told, `rm` removes a container by its ID or its name and answers "No such container"
    otherwise), the save stream, the host check and the staging root under tmp_path. The failures a test sets: create_fails
    "refused" (docker answers an error, nothing made), "timeout" or "interrupt" (the daemon made the container, its ID
    never came back), "timeout-before" (nothing made, no answer); cp_fails True (docker answers an error), "timeout" or
    "interrupt" (a part of the file written first); cp_dir (a folder copied to the wheel's path); cp_link (a dangling symlink
    copied to it); rm_fails."""
    b = bi()
    wheels = tmp_path / "wheels"
    wheels.mkdir()
    (wheels / WHEEL_FILE).write_bytes(SYN_WHEEL)
    wsha = hashlib.sha256(SYN_WHEEL).hexdigest()
    (tmp_path / "wheel.lock").write_text(_lock_text("carla==1.0", wsha), encoding="ascii")
    monkeypatch.setattr(b, "LOCK", tmp_path / "wheel.lock")
    monkeypatch.setattr(b, "CACHE", tmp_path / "cache")
    state: Dict[str, Any] = {"calls": [], "readings": [HOST, HOST], "tagged": None, "staged": None, "modes": None,
                             "base": IMAGES["autoware2"]["index_digest"], "server": READ["manifest_digest"], "wheels": wheels,
                             "wsha": wsha, "proof_out": None, "cp_bytes": SYN_WHEEL, "cp_fails": False, "cp_dir": False,
                             "create_fails": None, "rm_fails": False, "cp_link": False, "containers": {}}
    data, md, cd = _save_stream(labels=b.labels(IMAGES))
    state.update(data=data, md=md, cd=cd)

    def docker(*args: str, timeout: float = 120) -> str:
        state["calls"].append(list(args))
        if args[:1] == ("build",):
            ctx = Path(args[-1])
            files = sorted(p for p in ctx.rglob("*") if p.is_file())
            state["staged"] = sorted(str(p.relative_to(ctx)).replace("\\", "/") for p in files)
            state["modes"] = {str(p.relative_to(ctx)).replace("\\", "/"): p.stat().st_mode & 0o777 for p in files}
            state["tagged"] = state["md"]
        if args[:2] == ("image", "inspect"):
            answer = state["server"] if args[-1].startswith("carlasim/carla@") else state["base"]
            if answer is None:
                raise b.BuildError("docker image inspect: exit 1: No such image: %s" % args[-1])
            return answer
        if args[:1] == ("run",):
            return state["proof_out"] if state["proof_out"] is not None else ""
        if args[:1] == ("create",):
            how = state["create_fails"]
            if how == "refused":
                raise b.BuildError("docker create --pull: exit 1: the stand-in refuses")
            if how != "timeout-before":
                state["containers"][CID] = args[args.index("--name") + 1] if "--name" in args else None
            if how in ("timeout", "timeout-before"):
                raise subprocess.TimeoutExpired(["docker", "create"], timeout)
            if how == "interrupt":
                raise KeyboardInterrupt()
            return CID
        if args[:1] == ("cp",):
            src, dst = args[1], args[2]
            target = Path(dst, src.rsplit("/", 1)[1])
            if state["cp_fails"] is True:
                raise b.BuildError("docker cp: exit 1: Could not find the file in container %s" % CID)
            if state["cp_fails"]:
                target.write_bytes(state["cp_bytes"][:5])
                if state["cp_fails"] == "timeout":
                    raise subprocess.TimeoutExpired(["docker", "cp"], timeout)
                raise KeyboardInterrupt()
            if state["cp_dir"]:
                target.mkdir()
                (target / "inside").write_bytes(b"a file in the folder")
                return ""
            if state["cp_link"]:
                target.symlink_to(Path(dst, "no-such-target"))
                return ""
            target.write_bytes(state["cp_bytes"])
            return ""
        if args[:1] == ("rm",):
            if state["rm_fails"]:
                raise b.BuildError("docker rm: exit 1: the stand-in refuses")
            hit = [c for c, name in state["containers"].items() if args[-1] in (c, name)]
            if not hit:
                raise b.BuildError("docker rm %s: exit 1: Error response from daemon: No such container: %s" % (args[-1], args[-1]))
            del state["containers"][hit[0]]
            return args[-1]
        return ""

    def image_id(ref: str) -> Any:
        return state["tagged"] if ref == b.TAG else None

    def hostcheck(args: List[str]) -> subprocess.CompletedProcess:
        state["calls"].append(["hostcheck"] + list(args))
        if not args:
            return subprocess.CompletedProcess(args, 0, state["readings"].pop(0), "")
        before, after = (Path(a).read_text(encoding="utf-8").splitlines() for a in args[1:])
        changed = ["changed %s before=%s after=%s" % (x.split("=", 1)[0], x.split("=", 1)[1], y.split("=", 1)[1])
                   for x, y in zip(before, after) if x != y]
        return subprocess.CompletedProcess(args, 1 if changed else 0, "".join(c + "\n" for c in changed), "")

    monkeypatch.setattr(b, "docker", docker)
    monkeypatch.setattr(b, "image_id", image_id)
    monkeypatch.setattr(b, "hostcheck", hostcheck)
    monkeypatch.setattr(b, "docker_stream", lambda *a: (state["calls"].append(["stream"] + list(a)), _Popen(state["data"]))[1])
    state["b"] = b
    state["tmp"] = tmp_path
    return state


def _build(rig, **kw):
    return rig["b"].build(IMAGES, rig["wheels"], **kw)


def _no_docker_build(rig) -> bool:
    return not [c for c in rig["calls"] if c[:1] in (["build"], ["hostcheck"])]


# --- the wheel, copied out of the server image -------------------------------------------------------------------

def _created_name(rig) -> str:
    """The name take_wheel gave its container: --name's value in the one create call, of the script's own form."""
    (create,) = [c for c in rig["calls"] if c[:1] == ["create"]]
    assert "--name" in create, create
    name = create[create.index("--name") + 1]
    assert re.fullmatch(r"sdv-carla10-wheel-%d-[0-9a-f]{8}" % os.getpid(), name), name
    return name


def test_the_wheel_is_copied_out_of_the_server_by_digest_with_nothing_pulled_or_run_and_the_container_removed(rig):
    b = rig["b"]
    out = rig["tmp"] / "scratch-wheel"
    record = b.take_wheel(IMAGES, out)
    name = _created_name(rig)
    docker_calls = [c for c in rig["calls"] if c[:1] in (["image"], ["create"], ["cp"], ["rm"], ["start"], ["run"], ["pull"])]
    assert docker_calls == [["image", "inspect", "--format", "{{.Id}}", SERVER_REF],
                            ["create", "--pull", "never", "--platform", "linux/amd64", "--network", "none", "--name", name, SERVER_REF],
                            ["cp", "%s:%s/%s" % (CID, WHEEL_DIR_IN_SERVER, WHEEL_FILE), str(out)],
                            ["rm", CID]], docker_calls
    assert (out / WHEEL_FILE).read_bytes() == SYN_WHEEL and rig["containers"] == {}
    assert record == {"server": SERVER_REF, "container": CID, "name": name, "removed": True, "wheel": WHEEL_FILE,
                      "folder": str(out), "sha256": rig["wsha"]}
    b.take_wheel(IMAGES, rig["tmp"] / "scratch-wheel-2")
    assert len({c[c.index("--name") + 1] for c in rig["calls"] if c[:1] == ["create"]}) == 2, "each run names its own container"


@pytest.mark.parametrize("how, raised", [("timeout", subprocess.TimeoutExpired), ("interrupt", KeyboardInterrupt)])
def test_a_copy_that_times_out_or_is_interrupted_still_removes_the_container_and_its_part_and_the_failure_goes_on(rig, how, raised):
    """docker() raises subprocess.TimeoutExpired on its timeout and a Ctrl-C raises KeyboardInterrupt: neither is a
    BuildError, and the container in the shared Docker is removed all the same, then the same failure goes on."""
    b = rig["b"]
    rig["cp_fails"] = how
    with pytest.raises(raised):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert ["rm", CID] in rig["calls"] and rig["containers"] == {}, rig["calls"]
    assert not (rig["tmp"] / "w" / WHEEL_FILE).exists(), "the part the copy wrote is removed"


@pytest.mark.parametrize("how, raised", [("timeout", subprocess.TimeoutExpired), ("interrupt", KeyboardInterrupt)])
def test_a_create_whose_id_never_came_back_is_removed_by_the_scripts_own_name(rig, how, raised):
    """A create that timed out or was interrupted after the daemon made the container gives no ID: the container is
    found by the name the script gave it and removed, then the same failure goes on."""
    b = rig["b"]
    rig["create_fails"] = how
    with pytest.raises(raised):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    name = _created_name(rig)
    assert ["rm", name] in rig["calls"] and rig["containers"] == {}, rig["calls"]
    assert not [c for c in rig["calls"] if c[:1] == ["cp"]]


def test_a_create_that_made_nothing_ends_in_its_own_failure_and_one_docker_refused_is_not_followed_by_an_rm(rig):
    """A timed-out create that made nothing: the rm by name answers "No such container", which means nothing is left, and
    the timeout goes on. A create docker answered with an error made nothing, so nothing is removed (a name the script did
    not make is never removed)."""
    b = rig["b"]
    rig["create_fails"] = "timeout-before"
    with pytest.raises(subprocess.TimeoutExpired):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert [c for c in rig["calls"] if c[:1] == ["rm"]] == [["rm", _created_name(rig)]], rig["calls"]
    rig["calls"].clear()
    rig["create_fails"] = "refused"
    with pytest.raises(b.BuildError, match="the stand-in refuses"):
        b.take_wheel(IMAGES, rig["tmp"] / "w2")
    assert not [c for c in rig["calls"] if c[:1] == ["rm"]], rig["calls"]


def test_a_container_left_after_a_timed_out_copy_is_named_and_the_timeout_is_its_cause(rig):
    b = rig["b"]
    rig["cp_fails"], rig["rm_fails"] = "timeout", True
    with pytest.raises(b.BuildError) as e:
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    name = _created_name(rig)
    assert "TimeoutExpired" in str(e.value) and "the container %s, named %s, could not be removed" % (CID, name) in str(e.value)
    assert isinstance(e.value.__cause__, subprocess.TimeoutExpired)


def test_a_server_image_missing_from_the_store_is_refused_and_nothing_is_created_or_pulled(rig):
    b = rig["b"]
    rig["server"] = None
    with pytest.raises(b.BuildError, match="not in the image store"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    rig["server"] = "sha256:" + "3" * 64
    with pytest.raises(b.BuildError, match="not in the image store"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert not [c for c in rig["calls"] if c[:1] in (["create"], ["pull"], ["cp"])], rig["calls"]
    assert not (rig["tmp"] / "w").exists(), "the folder is made only once the server is found"


def test_a_failed_copy_still_removes_the_container_and_fails(rig):
    b = rig["b"]
    rig["cp_fails"] = True
    with pytest.raises(b.BuildError, match="Could not find the file"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert ["rm", CID] in rig["calls"] and rig["containers"] == {}
    assert not (rig["tmp"] / "w" / WHEEL_FILE).exists()


def test_a_container_that_cannot_be_removed_is_named_in_the_failure_after_the_good_copy_was_checked_and_kept(rig):
    b = rig["b"]
    rig["rm_fails"] = True
    with pytest.raises(b.BuildError) as e:
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    name = _created_name(rig)
    assert "the container %s, named %s, could not be removed" % (CID, name) in str(e.value), str(e.value)
    assert "the copy has the lock's sha256 and is kept" in str(e.value), str(e.value)
    assert (rig["tmp"] / "w" / WHEEL_FILE).read_bytes() == SYN_WHEEL


def test_a_bad_copy_is_checked_and_removed_though_the_container_cannot_be_removed(rig):
    """The rm's failure is raised after the copy is checked: a copy with another sha256 is removed, and the failure says
    so beside the container's name."""
    b = rig["b"]
    rig["cp_bytes"], rig["rm_fails"] = b"another wheel", True
    with pytest.raises(b.BuildError) as e:
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert "not the lock's" in str(e.value) and "the copy was removed" in str(e.value), str(e.value)
    assert "could not be removed: docker rm: exit 1: the stand-in refuses" in str(e.value)
    assert not (rig["tmp"] / "w" / WHEEL_FILE).exists() and not (rig["tmp"] / "w" / WHEEL_FILE).is_symlink()


def test_a_folder_copied_to_the_wheels_path_is_removed_and_refused_as_not_a_regular_file(rig):
    b = rig["b"]
    rig["cp_dir"] = True
    with pytest.raises(b.BuildError, match="a regular file"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert list((rig["tmp"] / "w").iterdir()) == [] and ["rm", CID] in rig["calls"]


def test_a_dangling_symlink_copied_to_the_wheels_path_is_removed_and_refused(rig):
    b = rig["b"]
    rig["cp_link"] = True
    try:
        with pytest.raises(b.BuildError, match="a regular file"):
            b.take_wheel(IMAGES, rig["tmp"] / "w")
    except OSError as err:
        pytest.skip("this host lets this user make no symlink: %s" % err)
    assert list((rig["tmp"] / "w").iterdir()) == [] and not (rig["tmp"] / "w" / WHEEL_FILE).is_symlink()
    assert ["rm", CID] in rig["calls"] and rig["containers"] == {}


def test_a_create_that_never_ran_raises_its_oserror_and_no_rm_follows(rig, monkeypatch):
    b = rig["b"]
    rigs = b.docker

    def docker(*args: str, timeout: float = 120) -> str:
        if args[:1] == ("create",):
            rig["calls"].append(list(args))
            raise OSError("fake: no docker binary")
        return rigs(*args, timeout=timeout)
    monkeypatch.setattr(b, "docker", docker)
    with pytest.raises(OSError, match="no docker binary"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert not [c for c in rig["calls"] if c[:1] == ["rm"]], rig["calls"]


def test_a_symlink_to_a_folder_copied_to_the_wheels_path_is_removed_the_folder_kept_and_refused(rig, monkeypatch):
    b = rig["b"]
    rigs = b.docker
    elsewhere = rig["tmp"] / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "kept").write_bytes(b"a file the link's folder holds")

    def docker(*args: str, timeout: float = 120) -> str:
        if args[:1] == ("cp",):
            rig["calls"].append(list(args))
            Path(args[2], args[1].rsplit("/", 1)[1]).symlink_to(elsewhere, target_is_directory=True)
            return ""
        return rigs(*args, timeout=timeout)
    monkeypatch.setattr(b, "docker", docker)
    try:
        with pytest.raises(b.BuildError, match="a regular file"):
            b.take_wheel(IMAGES, rig["tmp"] / "w")
    except OSError as err:
        if "symbolic link" in str(err):
            raise
        pytest.skip("this host lets this user make no symlink: %s" % err)
    assert list((rig["tmp"] / "w").iterdir()) == [] and (elsewhere / "kept").read_bytes() == b"a file the link's folder holds"
    assert ["rm", CID] in rig["calls"] and rig["containers"] == {}


def test_a_copied_wheel_whose_sha256_is_not_the_locks_is_removed_and_refused(rig):
    b = rig["b"]
    rig["cp_bytes"] = b"another wheel"
    with pytest.raises(b.BuildError, match="sha256"):
        b.take_wheel(IMAGES, rig["tmp"] / "w")
    assert not (rig["tmp"] / "w" / WHEEL_FILE).exists() and ["rm", CID] in rig["calls"]


def test_a_wheel_folder_in_the_repo_or_a_wheel_already_there_is_refused_before_docker_runs(rig, monkeypatch):
    b = rig["b"]
    monkeypatch.setattr(b, "REPO", rig["tmp"] / "repo")
    with pytest.raises(b.BuildError, match="inside the repo"):
        b.take_wheel(IMAGES, rig["tmp"] / "repo" / "sdv" / "carla10")
    out = rig["tmp"] / "w"
    out.mkdir()
    (out / WHEEL_FILE).write_bytes(b"kept")
    with pytest.raises(b.BuildError, match="exists"):
        b.take_wheel(IMAGES, out)
    assert (out / WHEEL_FILE).read_bytes() == b"kept" and rig["calls"] == [], rig["calls"]
    dangling = rig["tmp"] / "w-dangling"
    dangling.mkdir()
    try:
        (dangling / WHEEL_FILE).symlink_to(rig["tmp"] / "no-such-target")
    except (OSError, NotImplementedError) as err:
        pytest.skip("this host lets this user make no symlink: %s" % err)
    with pytest.raises(b.BuildError, match="exists"):
        b.take_wheel(IMAGES, dangling)
    assert rig["calls"] == [], rig["calls"]


def test_the_repo_itself_is_refused_as_a_wheel_folder_before_docker_runs(rig):
    b = rig["b"]
    with pytest.raises(b.BuildError, match="inside the repo"):
        b.take_wheel(IMAGES, REPO)
    assert rig["calls"] == [], rig["calls"]
    assert not b.inside_repo(Path(str(REPO) + "-sibling")), "a sibling whose name begins with the repo's is outside it"


def test_the_repo_by_another_spelling_is_refused_as_a_wheel_folder_and_as_the_staging_root(rig, monkeypatch):
    """On drvfs (/mnt/e under WSL) the file system ignores case, so another spelling of the repo's path names the same
    folder, and its string is no prefix of the repo's: the repo is judged by file identity. The stand-in: a second folder
    whose identity os.path.samefile reads as the repo's, as drvfs answers for a spelling of other case."""
    b = rig["b"]
    repo, alias = rig["tmp"] / "Repo", rig["tmp"] / "repo-by-another-spelling"
    for top in (repo, alias):
        (top / "sdv" / "carla10").mkdir(parents=True)
    monkeypatch.setattr(b, "REPO", repo)
    real = os.path.samefile

    def fold(p: Any) -> str:
        s = str(p)
        return str(repo) + s[len(str(alias)):] if s == str(alias) or s.startswith(str(alias) + os.sep) else s
    monkeypatch.setattr(os.path, "samefile", lambda x, y: real(fold(x), fold(y)))
    assert not b.inside_repo(rig["tmp"] / "elsewhere") and b.inside_repo(repo / "sdv")
    assert b.inside_repo(alias / "sdv" / "carla10") and b.inside_repo(alias / "not" / "made" / "yet")
    with pytest.raises(b.BuildError, match="inside the repo"):
        b.take_wheel(IMAGES, alias / "sdv" / "carla10")
    monkeypatch.setattr(b, "CACHE", alias / "cache")
    with pytest.raises(b.BuildError, match="inside the repo"):
        _build(rig)
    assert rig["calls"] == [] and not [p for top in (repo, alias) for p in top.rglob("*") if p.is_file()], rig["calls"]


@pytest.mark.parametrize("change, why", [
    (lambda e: e["amd64"].update(manifest_digest="sha256:abc"), "not sha256"),
    (lambda e: e["amd64"].update(manifest_digest="sha256:" + "a" * 64 + "x"), "not sha256"),
    (lambda e: e["amd64"].update(image_id="sha256:" + "4" * 64), "image_id"),
    (lambda e: e.update(repo="carlasim/carla:1.0"), "repo")], ids=["short-digest", "digest-with-a-tail", "id-not-the-manifest", "repo-with-tag"])
def test_a_server_entry_that_is_not_a_repo_at_its_manifest_digest_is_refused_before_docker_runs(rig, change, why):
    b = rig["b"]
    images = json.loads(json.dumps(IMAGES))
    change(images["carla10"])
    with pytest.raises(b.BuildError, match=why):
        b.take_wheel(images, rig["tmp"] / "w")
    assert rig["calls"] == [], rig["calls"]


# --- the build ------------------------------------------------------------------------------------------------

def test_the_build_stages_the_dockerfile_the_lock_the_entrypoint_and_the_wheel_only_outside_the_repo(rig):
    b = rig["b"]
    record = _build(rig)
    (argv,) = [c for c in rig["calls"] if c[:1] == ["build"]]
    assert rig["staged"] == sorted(["Dockerfile", "aw-entrypoint.sh", "wheel.lock", "wheels/" + WHEEL_FILE])
    assert not str(Path(argv[-1])).startswith(str(REPO)) and not Path(argv[-1]).exists(), "staged outside the repo, removed after"
    assert record["image_id"] == rig["md"] and record["config_digest"] == rig["cd"]
    assert record["pin"] == {"amd64": {"id": rig["md"], "config_digest": rig["cd"], "tag": TAG, "lock": "sdv/carla10/wheel.lock"},
                             "labels": b.labels(IMAGES)}
    assert record["dockerfile_sha256"] == hashlib.sha256(DOCKERFILE.read_bytes()).hexdigest()
    assert record["staged"]["wheels/" + WHEEL_FILE] == rig["wsha"]


def test_the_build_arguments_have_no_network_no_pull_no_attestation_and_the_three_labels(rig):
    b = rig["b"]
    _build(rig)
    (argv,) = [c for c in rig["calls"] if c[:1] == ["build"]]
    lbl = b.labels(IMAGES)
    assert argv[:6] == ["build", "-q", "--provenance=false", "--sbom=false", "--pull=false", "--network=none"], argv
    assert argv[6:12] == ["--build-arg", "SDV_BASE_DIGEST=" + lbl["sdv.carla10client.base_digest"],
                          "--build-arg", "SDV_SOURCES_SHA256=" + lbl["sdv.carla10client.sources_sha256"],
                          "--build-arg", "SDV_WHEEL_SHA256=" + lbl["sdv.carla10client.wheel_sha256"]], argv
    assert argv[argv.index("-t") + 1] == TAG and "--privileged" not in argv
    assert not [c for c in rig["calls"] if c[:1] in (["buildx"], ["pull"], ["create"])]
    assert lbl["sdv.carla10client.wheel_sha256"] == rig["wsha"]


@pytest.mark.parametrize("bad", [["--provenance=true"], ["--sbom=true"], ["--provenance=mode=max"], ["--attest", "type=sbom"], []],
                         ids=["provenance-true", "sbom-true", "provenance-mode", "attest", "neither-false"])
def test_provenance_or_sbom_other_than_false_is_refused(bad):
    b = bi()
    argv = ["build", "-q"] + bad + (["--provenance=false", "--sbom=false"] if bad else ["--pull=false"]) + ["-t", b.TAG, "ctx"]
    with pytest.raises(b.BuildError, match="provenance|sbom|attest"):
        b.check_build_argv(argv)
    b.check_build_argv(["build", "-q", "--provenance=false", "--sbom=false", "-t", b.TAG, "ctx"])


def test_a_provenance_or_sbom_argument_given_twice_is_refused():
    b = bi()
    with pytest.raises(b.BuildError, match="provenance|sbom|attest"):
        b.check_build_argv(["build", "--provenance=false", "--provenance=false", "--sbom=false", "-t", b.TAG, "ctx"])


def test_a_dockerfile_from_a_tag_or_another_digest_is_refused_before_docker_runs(rig, monkeypatch, tmp_path):
    b = rig["b"]
    text = DOCKERFILE.read_text(encoding="utf-8")
    pinned = IMAGES["autoware2"]["amd64"]["manifest_digest"]
    for other in (text.replace("@" + pinned, ":universe-jazzy-2.1.0"), text.replace(pinned, IMAGES["autoware2"]["index_digest"]),
                  text.replace(pinned, AW19_AMD64), text + "from ubuntu:24.04\n",
                  text.replace("ghcr.io/autowarefoundation/autoware@", "carlasim/carla@")):
        f = tmp_path / "Dockerfile"
        f.write_text(other, encoding="utf-8")
        monkeypatch.setattr(b, "DOCKERFILE", f)
        with pytest.raises(b.BuildError, match="FROM"):
            _build(rig)
    assert _no_docker_build(rig), rig["calls"]


@pytest.mark.parametrize("add, named", [
    ("COPY --from=carlasim/carla@%s /workspace/PythonAPI /tmp/api\n" % READ["manifest_digest"], "carlasim/carla@sha256:"),
    ("COPY --from=busybox:1.36 /bin/busybox /usr/local/bin/busybox\n", "busybox:1.36"),
    ("COPY --chown=aw \\\n     --from=alpine /etc/os-release /tmp/os-release\n", "alpine"),
    ("RUN --mount=type=bind,from=alpine:3.20,target=/mnt true\n", "alpine:3.20"),
    ("SYNTAX", "docker/dockerfile:1")], ids=["copy-from-the-server", "copy-from-tag", "copy-from-continued", "run-mount-from", "syntax"])
def test_a_dockerfile_naming_another_image_beside_its_from_is_refused_before_docker_runs(rig, monkeypatch, tmp_path, add, named):
    """COPY --from=, RUN --mount=...,from= and a `# syntax=` directive each name an image: the wheel comes into the
    context by `wheel` and --wheels, never by a second image the build would read."""
    b = rig["b"]
    text = DOCKERFILE.read_text(encoding="utf-8")
    other = "# syntax=docker/dockerfile:1\n" + text if add == "SYNTAX" else text.replace("\nUSER aw\n", "\n" + add + "USER aw\n")
    assert other != text
    f = tmp_path / "Dockerfile"
    f.write_text(other, encoding="utf-8")
    monkeypatch.setattr(b, "DOCKERFILE", f)
    with pytest.raises(b.BuildError) as e:
        _build(rig)
    assert named in str(e.value) and "image" in str(e.value), str(e.value)
    assert _no_docker_build(rig), rig["calls"]


def test_a_wheel_whose_sha256_is_not_the_locks_or_that_is_missing_is_refused_before_docker_runs(rig):
    b = rig["b"]
    (rig["wheels"] / WHEEL_FILE).write_bytes(b"another wheel")
    with pytest.raises(b.BuildError, match="sha256"):
        _build(rig)
    (rig["wheels"] / WHEEL_FILE).unlink()
    with pytest.raises(b.BuildError, match="no wheel"):
        _build(rig)
    assert _no_docker_build(rig), "refused before the host check is read"


def test_a_wheel_that_is_a_symlink_is_refused_though_its_target_has_the_locks_sha256(rig):
    b = rig["b"]
    whl = rig["wheels"] / WHEEL_FILE
    elsewhere = rig["wheels"].parent / "wheel-elsewhere.whl"
    elsewhere.write_bytes(whl.read_bytes())
    whl.unlink()
    try:
        whl.symlink_to(elsewhere)
    except (OSError, NotImplementedError) as err:
        pytest.skip("this host lets this user make no symlink: %s" % err)
    with pytest.raises(b.BuildError, match="no wheel %s in .*a regular file" % re.escape(WHEEL_FILE)):
        _build(rig)
    assert _no_docker_build(rig), rig["calls"]


@pytest.mark.parametrize("pin", ["carla==0.10.0", "numpy==1.0"])
def test_a_lock_that_does_not_pin_carla_1_0_is_refused_before_docker_runs(rig, pin):
    b = rig["b"]
    b.LOCK.write_text(_lock_text(pin, rig["wsha"]), encoding="ascii")
    with pytest.raises(b.BuildError, match="not carla==1.0"):
        _build(rig)
    assert _no_docker_build(rig), rig["calls"]


def test_a_lock_with_a_second_requirement_line_is_refused_before_docker_runs(rig):
    b = rig["b"]
    b.LOCK.write_text(b.LOCK.read_text(encoding="ascii") + "numpy==1.0\n", encoding="ascii")
    with pytest.raises(b.BuildError, match="not one"):
        _build(rig)
    assert _no_docker_build(rig), rig["calls"]


def test_a_base_missing_from_the_store_or_answered_with_another_id_is_refused_nothing_is_pulled(rig):
    b = rig["b"]
    for answer in (None, "sha256:" + "2" * 64, IMAGES["autoware"]["index_digest"]):     # the 1.9.0 base is not this one's
        rig["base"] = answer
        with pytest.raises(b.BuildError, match="not in the image store"):
            _build(rig)
    assert _no_docker_build(rig) and not [c for c in rig["calls"] if c[:1] == ["pull"]], rig["calls"]
    inspects = [c for c in rig["calls"] if c[:2] == ["image", "inspect"]]
    assert inspects and all(c[-1] == "ghcr.io/autowarefoundation/autoware@" + AW2["index_digest"] for c in inspects)


def test_the_host_check_is_read_before_and_after_and_a_changed_setting_fails_the_build(rig):
    b = rig["b"]
    record = _build(rig)
    order = [c[0] for c in rig["calls"] if c[0] in ("hostcheck", "build")]
    assert order[:3] == ["hostcheck", "build", "hostcheck"] and record["host_check"]["changed"] == []
    rig["readings"][:] = [HOST, HOST.replace("ipfrag_time=22", "ipfrag_time=3")]
    with pytest.raises(b.BuildError, match="changed net.ipv4.ipfrag_time before=22 after=3"):
        _build(rig)


def test_a_build_that_fails_after_the_first_reading_reads_the_host_check_again(rig, monkeypatch):
    b = rig["b"]
    real = b.docker

    def docker(*args: str, timeout: float = 120) -> str:
        if args[:1] == ("build",):
            rig["calls"].append(list(args))
            raise b.BuildError("docker build: exit 1: the stand-in fails")
        return real(*args, timeout=timeout)
    monkeypatch.setattr(b, "docker", docker)
    with pytest.raises(b.BuildError, match="the stand-in fails; the host check after it: the four settings as before"):
        _build(rig)
    assert [c[0] for c in rig["calls"] if c[0] in ("hostcheck", "build")][:3] == ["hostcheck", "build", "hostcheck"]


@pytest.mark.parametrize("config_cfg, why", [
    ({"User": "root", "Entrypoint": ["/sdv-aw/aw-entrypoint.sh"]}, "the user 'root'"),
    ({"User": "aw", "Entrypoint": ["/docker-entrypoint.sh"]}, "the entrypoint ['/docker-entrypoint.sh']"),
    ({"User": "aw"}, "the entrypoint None")])
def test_a_built_config_that_is_not_the_projects_entrypoint_and_aw_is_refused_before_the_proof_and_the_pin(rig, config_cfg, why):
    b = rig["b"]
    data, md, cd = _save_stream(config_cfg=config_cfg, labels=b.labels(IMAGES))
    rig.update(data=data, md=md, cd=cd)
    with pytest.raises(b.BuildError) as e:
        _build(rig, proof=True)
    assert why in str(e.value) and "nothing is proved or pinned" in str(e.value)
    assert not [c for c in rig["calls"] if c[:1] == ["run"]]


@pytest.mark.parametrize("key", LABEL_KEYS)
def test_a_built_config_whose_labels_are_not_the_ones_given_is_refused(rig, key):
    b = rig["b"]
    lbl = dict(b.labels(IMAGES), **{key: ("sha256:" + "0" * 64) if key == LABEL_KEYS[0] else "0" * 64})
    assert lbl[key] != b.labels(IMAGES)[key]
    data, md, cd = _save_stream(labels=lbl)
    rig.update(data=data, md=md, cd=cd)
    with pytest.raises(b.BuildError, match="labels"):
        _build(rig)


def test_a_built_image_that_is_not_linux_amd64_is_refused_before_the_proof_and_the_pin(rig):
    b = rig["b"]
    data, md, cd = _save_stream(arch="arm64", labels=b.labels(IMAGES))
    rig.update(data=data, md=md, cd=cd)
    with pytest.raises(b.BuildError, match="linux/arm64, not linux/amd64"):
        _build(rig, proof=True)
    assert not [c for c in rig["calls"] if c[:1] == ["run"]]


def test_a_built_image_that_is_not_linux_is_refused_before_the_proof_and_the_pin(rig):
    b = rig["b"]
    data, md, cd = _save_stream(os_name="windows", labels=b.labels(IMAGES))
    rig.update(data=data, md=md, cd=cd)
    with pytest.raises(b.BuildError, match="windows/amd64, not linux/amd64"):
        _build(rig, proof=True)
    assert not [c for c in rig["calls"] if c[:1] == ["run"]]


def test_a_staging_root_inside_the_repo_is_refused_before_the_host_check_or_docker(rig, monkeypatch, tmp_path):
    b = rig["b"]
    monkeypatch.setattr(b, "REPO", tmp_path / "repo")
    monkeypatch.setattr(b, "CACHE", tmp_path / "repo" / "cache")
    with pytest.raises(b.BuildError, match="inside the repo"):
        _build(rig)
    assert _no_docker_build(rig) and not (tmp_path / "repo").exists()


def test_a_wheel_whose_bytes_change_as_it_is_staged_is_refused_before_docker_builds(rig, monkeypatch):
    b = rig["b"]
    real = b.shutil

    def copyfile(src: Any, dst: Any) -> Any:
        got = real.copyfile(src, dst)
        if Path(dst).as_posix().endswith("/wheels/" + WHEEL_FILE):
            Path(dst).write_bytes(Path(dst).read_bytes() + b"altered")
        return got
    monkeypatch.setattr(b, "shutil", types.SimpleNamespace(copyfile=copyfile, rmtree=real.rmtree))
    with pytest.raises(b.BuildError, match=r"the staged wheel's sha256 is [0-9a-f]{64}, not the lock's"):
        _build(rig)
    assert not [c for c in rig["calls"] if c[:1] == ["build"]], rig["calls"]


def _image_before(rig, monkeypatch, before: str, repo_tags: List[str]) -> None:
    """The rig with the tag naming BEFORE until the build, BEFORE still in the store afterwards, and its tags after the build
    REPO_TAGS (what `docker image inspect --format {{json .RepoTags}}` prints)."""
    b = rig["b"]
    rig["tagged"] = before
    real_docker, real_image_id = b.docker, b.image_id

    def docker(*args: str, timeout: float = 120) -> str:
        if args[:2] == ("image", "inspect") and "{{json .RepoTags}}" in args:
            rig["calls"].append(list(args))
            return json.dumps(repo_tags)
        return real_docker(*args, timeout=timeout)

    monkeypatch.setattr(b, "docker", docker)
    monkeypatch.setattr(b, "image_id", lambda ref: before if ref == before else real_image_id(ref))


def test_a_rebuild_keeps_the_image_images_json_pins_though_the_tag_no_longer_names_it(rig, monkeypatch):
    pinned = IMAGES["carla10client"]["amd64"]["id"]
    _image_before(rig, monkeypatch, pinned, [])
    record = _build(rig)
    assert record["image_id"] == rig["md"] != pinned
    assert not [c for c in rig["calls"] if c[:2] == ["image", "rm"]], rig["calls"]
    assert record["replaced_image"] == {"id": pinned, "left": "kept (images.json pins it)"}


def test_a_rebuild_removes_by_its_id_the_untagged_image_the_tag_named_before_when_images_json_does_not_pin_it(rig, monkeypatch):
    old = "sha256:" + "1" * 64
    assert old != IMAGES["carla10client"]["amd64"]["id"]
    _image_before(rig, monkeypatch, old, [])
    record = _build(rig)
    assert ["image", "rm", old] in rig["calls"], rig["calls"]
    assert record["replaced_image"] == {"id": old, "left": "removed (untagged by this build)"}


def test_a_rebuild_keeps_the_old_image_another_tag_still_names(rig, monkeypatch):
    old = "sha256:" + "1" * 64
    _image_before(rig, monkeypatch, old, ["other:tag"])
    record = _build(rig)
    assert not [c for c in rig["calls"] if c[:2] == ["image", "rm"]], rig["calls"]
    assert record["replaced_image"] == {"id": old, "left": "kept (another tag names it)"}


# --- the proof, read inside the built image ---------------------------------------------------------------------

MSG_FILES = {"geometry_msgs.msg": "/opt/ros/jazzy/lib/python3.12/site-packages/geometry_msgs/msg/__init__.py",
             "nav_msgs.msg": "/opt/ros/jazzy/lib/python3.12/site-packages/nav_msgs/msg/__init__.py",
             "autoware_perception_msgs.msg": "/opt/autoware/autoware_perception_msgs/local/lib/python3.12/dist-packages/"
                                             "autoware_perception_msgs/msg/__init__.py"}


def _proof_doc(**over: Any) -> Dict[str, Any]:
    base = {"python3": VENV + "/bin/python3", "executable": VENV + "/bin/python3", "base_prefix": "/usr",
            "carla_file": VENV + "/lib/python3.12/site-packages/carla/__init__.py", "carla_version": "1.0", "client_version": "1.0",
            "rclpy_file": "/opt/ros/jazzy/lib/python3.12/site-packages/rclpy/__init__.py", "msg_modules": dict(MSG_FILES),
            "venv_dists": ["carla", "pip"], "opt_sdv_carla10": ["venv"], "sdv_dir": False,
            "venv_command": ["/usr/bin/python3 -m venv --system-site-packages " + VENV]}
    base.update(over)
    return base


def test_the_proofs_judge_passes_carla_1_0_from_the_venv_beside_rclpy_in_one_process():
    assert bi().proof_problems(_proof_doc()) == []
    assert bi().MSG_MODULES == tuple(MSG_FILES)


@pytest.mark.parametrize("over, why", [
    ({"carla_version": "0.10.0"}, "1.0"),
    ({"client_version": "0.10.0"}, "client"),
    ({"carla_file": "/usr/lib/python3/dist-packages/carla/__init__.py"}, "venv"),
    ({"python3": "/usr/bin/python3"}, "python3"),
    ({"executable": "/usr/bin/python3.12"}, "python3"),
    ({"base_prefix": "/opt/autoware-venv"}, "base"),
    ({"base_prefix": None}, "base"),
    ({"rclpy_file": "error: ModuleNotFoundError: No module named 'rclpy'"}, "rclpy"),
    ({"rclpy_file": VENV + "/lib/python3.12/site-packages/rclpy/__init__.py"}, "rclpy"),
    ({"msg_modules": dict(MSG_FILES, **{"nav_msgs.msg": "error: ModuleNotFoundError: No module named 'nav_msgs'"})}, "nav_msgs"),
    ({"msg_modules": dict(MSG_FILES, **{"nav_msgs.msg": VENV + "/lib/python3.12/site-packages/nav_msgs/msg/__init__.py"})}, "nav_msgs"),
    ({"rclpy_file": "/opt/ros/humble/lib/python3.10/site-packages/rclpy/__init__.py"}, "rclpy"),
    ({"msg_modules": {k: v for k, v in MSG_FILES.items() if k != "autoware_perception_msgs.msg"}}, "autoware_perception_msgs"),
    ({"venv_dists": ["carla", "numpy", "pip"]}, "numpy"),
    ({"venv_dists": ["pip"]}, "carla"),
    ({"opt_sdv_carla10": ["venv", "client10.py"]}, "/opt/sdv-carla10"),
    ({"sdv_dir": True}, "/sdv"),
    # the venv's pyvenv.cfg 'command' line, the one read that tells which python3 made it: a venv the base image's
    # /opt/autoware-venv/bin/python3 makes has the same base prefix, home and executable lines
    ({"venv_command": ["/opt/autoware-venv/bin/python3 -m venv --system-site-packages " + VENV]}, "made by"),
    ({"venv_command": ["/usr/bin/python3 -m venv " + VENV]}, "made by"),
    ({"venv_command": []}, "made by"),
    ({"venv_command": "error: FileNotFoundError: pyvenv.cfg"}, "made by"),
    ({"base_prefix": "/usr/local"}, "base"),
    # two command lines, the right one twice: the judge wants exactly one
    ({"venv_command": ["/usr/bin/python3 -m venv --system-site-packages " + VENV] * 2}, "made by")])
def test_the_proofs_judge_names_each_way_the_image_would_not_be_the_venvs_carla_and_the_entrypoint_only(over, why):
    problems = bi().proof_problems(_proof_doc(**over))
    assert problems and any(why in p for p in problems), problems


@pytest.mark.parametrize("stderr, stdout, want", [("the error text", "the output text", "the error text"),
                                                  ("", "the output text", "the output text")])
def test_a_failing_docker_call_names_its_stderr_and_its_stdout_only_when_stderr_is_empty(monkeypatch, stderr, stdout, want):
    b = bi()

    def run(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(b.subprocess, "run", run)
    with pytest.raises(b.BuildError) as e:
        b.docker("rm", "-f", "x")
    assert str(e.value) == "docker rm -f: exit 1: " + want


def test_the_launch_environment_puts_the_venv_first():
    assert bi().LAUNCH_ENV == "export PATH=%s/bin:$PATH" % VENV


def test_the_proof_script_reads_every_key_its_judge_reads():
    """The reads and the judge must name the same keys."""
    b = bi()
    for key in ("python3", "executable", "base_prefix", "carla_file", "carla_version", "client_version", "rclpy_file", "msg_modules", "venv_dists",
                "opt_sdv_carla10", "sdv_dir", "venv_command"):
        assert '"%s"' % key in b.PROOF_PY, key
    assert "import rclpy" in b.PROOF_PY and "import carla" in b.PROOF_PY
    assert repr(b.MSG_MODULES) in b.PROOF_PY and repr(b.OPT_DIR) in b.PROOF_PY


def test_the_proof_says_the_base_prefix_does_not_tell_which_python3_made_the_venv_and_the_command_line_does():
    """A venv the base image's /opt/autoware-venv/bin/python3 makes has the system's /usr as its base prefix too: sys.base_prefix
    is never a venv. The words say what the read holds, and the judge wants the pyvenv.cfg line the system's python3 writes."""
    b = bi()
    doc = " ".join((b.__doc__ or "").split())
    assert "does not tell which python3 made the venv" in doc and "not the base image's own venv" not in doc, doc
    assert b.VENV_COMMAND == "/usr/bin/python3 -m venv --system-site-packages " + VENV
    words = " ".join(b.proof_problems(_proof_doc(base_prefix="/opt/autoware-venv")))
    assert "such as the base image's" not in words and "/opt/autoware-venv" in words, words


STANDIN_CARLA = '''"""A stand-in for the CARLA client module: no server is reached, and the client's own version is not the dist-info's."""


class Client:
    def __init__(self, host, port):
        self.where = (host, port)

    def get_client_version(self):
        return "client-of-the-stand-in"
'''


def _dist_info(site: Path, name: str, version: str) -> None:
    d = site / ("%s-%s.dist-info" % (name.replace("-", "_"), version))
    d.mkdir(parents=True)
    (d / "METADATA").write_text("Metadata-Version: 2.1\nName: %s\nVersion: %s\n" % (name, version), encoding="ascii")


@pytest.mark.skipif(os.name != "posix", reason="the proof's script runs under bash with a POSIX venv")
def test_the_proof_script_reads_the_layout_it_runs_in(tmp_path, monkeypatch):
    """PROOF_PY executed by proof() itself, through a docker stand-in that runs the bash command docker would be given, on
    a stand-in of the image's layout: a throwaway venv (python -m venv --without-pip) at OPT/venv beside an extra entry,
    carla and its dist-info (another version than the client's own) and a second dist in the venv's site packages, rclpy
    and the three message packages on PYTHONPATH with an rclpy dist-info there (which the venv's list must not show), and
    a folder standing for /sdv. The image's paths are replaced in the command, each exactly once. A second run names the
    interpreter by another path than PATH's python3, so that `python3` is shown to be which's answer, not sys.executable."""
    b = bi()
    opt, ros, sdv = tmp_path / "opt", tmp_path / "ros", tmp_path / "sdv"
    venv = opt / "venv"
    subprocess.run([sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=300, capture_output=True)
    site = Path(subprocess.run([str(venv / "bin" / "python"), "-c", "import sysconfig; print(sysconfig.get_paths()['purelib'])"],
                               check=True, timeout=60, capture_output=True, text=True).stdout.strip())
    (site / "carla").mkdir(parents=True)
    (site / "carla" / "__init__.py").write_text(STANDIN_CARLA, encoding="ascii")
    _dist_info(site, "carla", "1.0.post9")
    _dist_info(site, "sdv-standin-extra", "0.1")
    (opt / "client10.py").write_text("", encoding="ascii")
    for pkg in ("rclpy",) + tuple(m.split(".")[0] for m in b.MSG_MODULES):
        (ros / pkg).mkdir(parents=True)
        (ros / pkg / "__init__.py").write_text("", encoding="ascii")
    for mod in b.MSG_MODULES:
        (ros / mod.split(".")[0] / "msg").mkdir()
        (ros / mod.split(".")[0] / "msg" / "__init__.py").write_text("", encoding="ascii")
    _dist_info(ros, "rclpy", "0.0")
    sdv.mkdir()
    env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(ros), "PYTHONNOUSERSITE": "1", "PYTHONDONTWRITEBYTECODE": "1",
           "HOME": str(tmp_path), "LC_ALL": "C.UTF-8"}
    subs = [(b.VENV, str(venv), 1), (b.OPT_DIR, str(opt), 2), ('"/sdv"', '"%s"' % sdv, 1)]     # how often each stands
    calls: List[List[str]] = []
    ID = "sha256:" + "5" * 64

    def docker(*args: str, timeout: float = 120) -> str:
        calls.append(list(args))
        assert list(args[-3:-1]) == ["bash", "-c"] and args[-4] == ID, args
        script = args[-1]
        assert script == "%s && exec /usr/bin/env python3 -c %s" % (b.LAUNCH_ENV, b._sh_quote(b.PROOF_PY)), "the command proof() gives"
        for old, new, times in subs:
            assert script.count(old) == times, (old, times, script)
            script = script.replace(old, new)
        done = subprocess.run(["bash", "-c", script], env=env, cwd=str(tmp_path), capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stderr
        return done.stdout.strip()
    monkeypatch.setattr(b, "docker", docker)
    record = b.proof(ID)
    r = record["reads"]
    assert r["python3"] == str(venv / "bin" / "python3") == r["executable"], r
    assert r["base_prefix"] == sys.base_prefix, "the throwaway venv's base is the interpreter that made it"
    (made,) = r["venv_command"]
    assert made.startswith(sys.executable + " -m venv ") and made.endswith(" " + str(venv)) and "--without-pip" in made, made
    assert r["carla_file"] == str(site / "carla" / "__init__.py")
    assert (r["carla_version"], r["client_version"]) == ("1.0.post9", "client-of-the-stand-in"), "the dist-info's, then the client's own"
    assert r["rclpy_file"] == str(ros / "rclpy" / "__init__.py")
    assert r["msg_modules"] == {m: str(ros / m.split(".")[0] / "msg" / "__init__.py") for m in b.MSG_MODULES}
    assert r["venv_dists"] == ["carla", "sdv-standin-extra"], "the venv's site packages only: not PYTHONPATH's rclpy"
    assert (r["opt_sdv_carla10"], r["sdv_dir"]) == (["client10.py", "venv"], True)
    assert record["image"] == ID and record["problems"] == b.proof_problems(r) and any("/sdv (read True)" in p for p in record["problems"])
    subs.append(("exec /usr/bin/env python3 -c", "exec %s -c" % (venv / "bin" / "python"), 1))
    sdv.rmdir()
    r2 = b.proof(ID)["reads"]
    assert (r2["python3"], r2["executable"]) == (str(venv / "bin" / "python3"), str(venv / "bin" / "python")), r2
    assert r2["sdv_dir"] is False and len(calls) == 2


def test_the_proof_says_the_entrypoint_it_runs_is_the_trees_and_the_baked_one_is_held_by_the_build():
    """The proof mounts the tree's sdv/aw over /sdv-aw, as every run does, so the entrypoint that runs is the tree's: the
    docstring says the baked one is never run and what holds it instead."""
    b = bi()
    doc = " ".join((b.__doc__ or "").split()) + " " + " ".join((b.run_argv.__doc__ or "").split())
    for words in ("the entrypoint that runs is the tree's", "the baked entrypoint is never run",
                  "its bytes by the sources label", "its path by the config's entrypoint", "its mode by the Dockerfile's chmod"):
        assert words in doc, words


def test_the_proof_runs_the_built_image_by_id_under_the_projects_flags_with_only_the_entrypoint_mounted(rig):
    b = rig["b"]
    rig["proof_out"] = "\n".join(["== reads", json.dumps(_proof_doc()), "== end"])
    record = _build(rig, proof=True)
    runs = [c for c in rig["calls"] if c[:1] == ["run"]]
    assert len(runs) == 1, runs
    argv = runs[0]
    for opt, value in (("--network", "none"), ("--pull", "never"), ("--platform", "linux/amd64"), ("--user", "aw"),
                       ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges"), ("--entrypoint", "/sdv-aw/aw-entrypoint.sh")):
        assert argv.count(opt) == 1 and argv[argv.index(opt) + 1] == value, (opt, argv)
    assert "--rm" in argv and rig["md"] in argv and b.TAG not in argv, "by ID, never by tag"
    assert not [a for a in argv if a.startswith(("--privileged", "--cap-add", "--publish", "--pid", "--ipc", "--userns", "--gpus",
                                                 "--device"))], argv
    mounts = [argv[i + 1] for i, a in enumerate(argv) if a == "-v"]
    assert mounts == ["%s:/sdv-aw:ro" % (b.REPO / "sdv" / "aw")], "the entrypoint's folder only, read-only: no tool is mounted"
    assert argv.count("-e") == 1 and argv[argv.index("-e") + 1] == "ROS_LOG_DIR=/tmp/ros-log", argv
    assert b.LAUNCH_ENV in " ".join(argv)
    assert record["proof"]["problems"] == [] and record["proof"]["reads"]["carla_version"] == "1.0"


def test_a_proof_that_reads_a_problem_fails_the_build(rig):
    b = rig["b"]
    rig["proof_out"] = "\n".join(["== reads", json.dumps(_proof_doc(carla_version="0.10.0")), "== end"])
    with pytest.raises(b.BuildError, match="the proof of"):
        _build(rig, proof=True)


def test_a_proof_by_tag_or_by_anything_but_a_full_id_is_refused_before_docker_runs(rig):
    b = rig["b"]
    for ref in (b.TAG, "sdv-carla10client", "sha256:abc", "sha256:" + "A" * 64, "0" * 64, SERVER_REF):
        with pytest.raises(b.BuildError, match="by its ID"):
            b.proof(ref)
    assert rig["calls"] == [], rig["calls"]


def test_the_proof_command_defaults_to_images_jsons_carla10client_id(rig, capsys):
    b = rig["b"]
    rig["proof_out"] = "\n".join(["== reads", json.dumps(_proof_doc()), "== end"])
    assert b.main(["proof"]) == 0
    (run,) = [c for c in rig["calls"] if c[:1] == ["run"]]
    assert IMAGES["carla10client"]["amd64"]["id"] in run
    assert json.loads(capsys.readouterr().out)["problems"] == []
    rig["proof_out"] = "\n".join(["== reads", json.dumps(_proof_doc(sdv_dir=True)), "== end"])
    assert b.main(["proof"]) == 1


def test_the_wheel_command_prints_its_record_and_a_refusal_exits_1_in_one_line(rig, capsys):
    b = rig["b"]
    assert b.main(["wheel", "--out", str(rig["tmp"] / "w")]) == 0
    assert json.loads(capsys.readouterr().out)["sha256"] == rig["wsha"]
    assert b.main(["wheel", "--out", str(rig["tmp"] / "w")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("build_image: ") and err.count("\n") == 1 and "exists" in err, err


def test_a_wheel_command_whose_docker_times_out_exits_1_in_one_line(rig, capsys):
    b = rig["b"]
    rig["create_fails"] = "timeout"
    assert b.main(["wheel", "--out", str(rig["tmp"] / "w")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("build_image: ") and err.count("\n") == 1 and "timed out" in err, err
    assert rig["containers"] == {}


def test_a_docker_error_over_several_lines_reaches_stderr_as_one_line(rig, monkeypatch, capsys):
    b = rig["b"]
    rigs = b.docker

    def docker(*args: str, timeout: float = 120) -> str:
        if args[:1] == ("create",):
            raise b.BuildError("docker create: exit 1: first\nsecond")
        return rigs(*args, timeout=timeout)
    monkeypatch.setattr(b, "docker", docker)
    assert b.main(["wheel", "--out", str(rig["tmp"] / "w")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("build_image: ") and err.count("\n") == 1 and "first second" in err, err


FAKE_DOCKER = """#!/bin/sh
PATH=/usr/bin:/bin
case "$1" in
  rm) echo "Error response from daemon: No such container: $2" >&2; exit 1 ;;
  cp) exec sleep 30 ;;
  image) echo "a stand-in that knows no image" >&2; exit 1 ;;
esac
exit 3
"""


@pytest.mark.skipif(os.name != "posix", reason="the stand-in docker is a POSIX shell script")
def test_the_real_docker_and_image_id_keep_stderr_time_out_and_read_the_exit_code(tmp_path, monkeypatch):
    """docker() and image_id() themselves, never the rig's: a stand-in `docker` alone on PATH (nothing else is found there,
    so no real docker can run)."""
    b = bi()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(FAKE_DOCKER, encoding="ascii")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    with pytest.raises(b.BuildError, match="No such container: x"):
        b.docker("rm", "x")
    with pytest.raises(subprocess.TimeoutExpired):
        b.docker("cp", "a:/b", str(tmp_path), timeout=0.5)
    assert b.image_id("sdv-carla10client:local") is None


# =================================================================================================================
# CI, licences.md and the README
# =================================================================================================================

def _ci_mypy_paths(text: str) -> List[str]:
    """The paths tooling.yml's one mypy command checks (the command and its continued lines), in its order."""
    lines = text.split("\n")
    start = next(i for i, ln in enumerate(lines) if ln.strip().startswith("mypy --no-incremental"))
    words: List[str] = []
    for ln in lines[start:]:
        words += ln.strip().rstrip("\\").split()
        if not ln.rstrip().endswith("\\"):
            break
    return [w for w in words if w == "tests" or w.startswith(("scripts/", "sdv/"))]


def test_ci_checks_the_fourth_build_image_on_its_own_and_never_beside_the_others():
    """Four standalone image builders share the module name build_image: CI checks each in its own mypy call. The one mypy
    command reaches sdv/carla10's only through its directory, and then only with the file excluded there."""
    text = TOOLING.read_text(encoding="utf-8")
    m = re.search(r"for f in ([^;\n]+); do\n\s+mypy --no-incremental \"\$f\"\n", text)
    assert m is not None, "no one-by-one mypy loop in tooling.yml"
    loop = m.group(1).split()
    assert loop == ["sdv/connector/build_image.py", "sdv/rosvss/build_image.py", "sdv/carlaif/build_image.py",
                    "sdv/carla10/build_image.py"], loop
    assert all((REPO / f).is_file() for f in loop)
    paths = _ci_mypy_paths(text)
    assert "sdv/carla10/build_image.py" not in paths
    excluded = re.search(r"--exclude '([^']+)'", text)
    assert "sdv/carla10" not in paths or (excluded is not None and re.search(excluded.group(1), "sdv/carla10/build_image.py")), paths


def test_licences_names_the_1_0_wheel_lock_and_the_server_image_and_renumbers_no_group():
    text = LICENCES.read_text(encoding="utf-8")
    m = re.search(r"^\| (L\d+) \| \[sdv/carla10/wheel\.lock\]\(carla10/wheel\.lock\) \|$", text, re.M)
    assert m is not None, "no lock group for sdv/carla10/wheel.lock"
    assert "| L5 | [sdv/carlaif/wheel.lock](carlaif/wheel.lock) |" in text and "| L16 | [orin-native/" in text, "no group renumbered"
    row = re.search(r"^\| carla \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$", text, re.M)
    assert row is not None
    assert "1.0" in [v.strip() for v in row.group(1).split(",")] and m.group(1) in [g.strip() for g in row.group(2).split(",")]
    assert m.group(1) == "L17", m.group(1)
    groups = re.findall(r"^\| (L\d+) \| ", text, re.M)
    assert all(groups.count(g.strip()) == 1 for g in row.group(2).split(",")), groups
    server = [ln for ln in text.splitlines() if ln.startswith("|") and "carlasim/carla" in ln]
    assert len(server) == 1 and "[images.json](stack/images.json)" in server[0] and "not vendored" in server[0], server
    assert "[wheel.lock](carla10/wheel.lock)" in text
    (cells,) = [ln.split("|") for ln in text.splitlines() if ln.startswith("| CARLA server, client and simulation assets |")]
    assert re.search(r"\b1\.0\b", cells[2]), "the CARLA row's version cell names 1.0: %s" % cells[2]
    aws = [ln for ln in text.splitlines() if ln.startswith("| Autoware universe / ROS Jazzy |")]
    assert aws and any("carla10" in ln for ln in aws), "an Autoware row names carla10's base"


def test_the_readme_names_each_file_of_the_directory_and_the_never_compared_rule():
    text = README.read_text(encoding="utf-8")
    files = sorted(str(p.relative_to(CARLA10)).replace("\\", "/") for p in CARLA10.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    cells = re.findall(r"^\| ([^|]+) \|", text, re.M)
    named = {n for cell in cells for n in re.findall(r"`([^`]+)`", cell)}
    assert set(files) <= named | {"README.md"}, set(files) - named
    assert "never compared" in text and "0.10.0" in text
    assert "\n## What this does not show\n" in text
    for words in ("build_image.py wheel --out DIR", "build_image.py build --wheels DIR", "build_image.py proof", "carla10client",
                  "carla10", "--pull never", "LAUNCH_ENV"):
        assert words in text, words


@pytest.mark.parametrize("words", [
    "the run's Autoware image (`images.json`'s `autoware` entry on 1.9.0, and on 2.1.0 its `autoware2` entry, the client "
    "image's base)",
    "On Autoware 1.9.0 (`images.json`'s `autoware` entry), Autoware runs by `sdv/carlaif/launch/sdv_autoware.launch.xml`",
    "On Autoware 2.1.0 (`images.json`'s `autoware2` entry, the client image's base), Autoware runs by "
    "`sdv/carlaif/launch/sdv_autoware2.launch.xml` instead",
    "the graph `sdv/carlaif/config/autoware-main-sdv2.yaml`, autoware_launch 0.53.0's graph with the same changes as the 1.9.0 graph",
    "The 1.9.0 launch and graph stay as they were",
    "For Autoware 2.1.0, the tests read its launch and graph as text: that its aggregator checks only what they mirror, or "
    "which nodes of a running graph take the launch's three parameters, is not shown.",
])
def test_the_readme_names_the_autoware_version_each_run_takes_and_what_is_not_shown_for_2_1_0(words):
    assert words in " ".join(README.read_text(encoding="utf-8").split()), words


def test_the_readme_holds_no_figure_the_results_guard_would_question():
    guard = _load("carla10_tests_results_guard", REPO / "scripts" / "ci" / "results_guard.py")
    text = README.read_text(encoding="utf-8")
    assert [m.group(0) for m in guard.FIGURE.finditer(text)] == []


def test_the_image_build_files_are_ascii_with_lf_line_ends():
    for f in (DOCKERFILE, LOCK, README, CARLA10 / "build_image.py", Path(__file__)):
        data = f.read_bytes()
        assert b"\r" not in data and all(c < 128 for c in data), f
    assert os.path.basename(__file__) == "test_sdv_carla10_image.py"
