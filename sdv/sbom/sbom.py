#!/usr/bin/env python3
"""sbom.py -- the list of the third-party software the platform is built from (sdv/sbom), as CycloneDX JSON.

    python3 sdv/sbom/sbom.py write     read the repo's pin files, write sbom.cdx.json
    python3 sdv/sbom/sbom.py check     exit 1 when the list is stale, or lacks a pin that a tracked file holds
    python3 sdv/sbom/sbom.py loose     print the references that can change under the same name

Two readings, kept apart on purpose. The READERS know each pin file's form and give components with their version and
source. PINS knows no file: it looks through every tracked file for the shapes a pin has (an image by digest, a wheel
hash, `name==version`, an action, a commit beside a fetch, a download address). `check` fails when PINS finds a value
that no component carries, so a new pin needs a reader, or a row in known.json.

What a pin stands for but does not say (the packages inside an image, the modules a lock file resolves) is in captures/,
one table each. A table names the pin it was read for; when that pin moves, `check` fails until the table is read again.
known.json holds the rest by hand: the hosts' own software, the licences, and what is left out with its reason.

Standard library only. No network: sdv/sbom/lookup.py asks the public databases.
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, NamedTuple, Optional, Sequence, Set, Tuple
from urllib.parse import quote, unquote

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
OUT = "sbom.cdx.json"
CAPTURES = "sdv/sbom/captures/"
# Not read for pins: prose, results, the tests' made-up values, and this directory's own output.
SKIP = re.compile(r"^(docs/|results/|tests/|sdv/sbom/)|\.(md|png|jpg|svg|jar|jsonl)$|figure-allowlist\.txt$|SHA256SUMS")
LOCKLIKE = re.compile(r"(^|/)(requirements[^/]*\.(lock|txt)|[^/]+\.lock|[^/]*Dockerfile[^/]*|package(-lock)?\.json|go\.(mod|sum)|pom\.xml|"
                      r"verification-metadata\.xml|gradle-wrapper\.properties|[^/]+\.gradle(\.kts)?|MODULE\.bazel[^/]*|WORKSPACE|"
                      r"layers\.txt|[^/]+\.bb|Cargo\.toml|rust-toolchain\.toml|\.github/workflows/[^/]+\.ya?ml)$")


class Component(NamedTuple):
    purl: str
    name: str
    version: str
    source: str              # where the bytes come from
    use: str                 # image | app | build | ci | test | host | vendored
    file: str                # the file that holds the pin
    pins: Tuple[str, ...]    # the values PINS must find here
    licence: str = ""


class SbomError(Exception):
    """A pin file that a reader cannot read."""


def tracked(repo: Path = REPO) -> List[str]:
    got = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True)
    return sorted(p for p in got.stdout.decode("utf-8").split("\0") if p)


def text(repo: Path, path: str) -> str:
    return (repo / path).read_bytes().decode("utf-8", "replace")


def constants(repo: Path, path: str) -> Dict[str, Any]:
    """The literal module-level constants of a Python file, read without running it."""
    out: Dict[str, Any] = {}
    for node in ast.parse(text(repo, path)).body:
        names = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if names and isinstance(names[0], ast.Name) and getattr(node, "value", None) is not None:
            try:
                out[names[0].id] = ast.literal_eval(node.value)              # type: ignore[attr-defined]
            except ValueError:
                pass
    return out


def github(url: str, commit: str) -> str:
    owner, name = re.sub(r"\.git$", "", url.split("github.com/")[1]).split("/")[:2]
    return "pkg:github/%s/%s@%s" % (owner.lower(), name.lower(), commit)


def generic(name: str, version: str) -> str:
    return "pkg:generic/%s@%s" % (quote(name, safe=""), quote(version, safe=""))


# --- the readers -----------------------------------------------------------------------------------------------------

REQ = re.compile(r"^([A-Za-z0-9._-]+)==([^\s\\;]+)[^\n]*\n((?:[ \t]+(?:--hash|#)[^\n]*\n?)*)", re.M)


def read_requirements(repo: Path, path: str) -> Iterable[Component]:
    use = "ci" if path.startswith("scripts/ci/") or path.endswith("requirements-ci.lock") else \
        "test" if path.endswith(("requirements-dev.lock", "requirements-dry.lock")) else \
        "build" if "/vss/" in path or "/feeder/" in path else "image"
    for name, version, tail in REQ.findall(text(repo, path)):
        hashes = re.findall(r"--hash=sha256:([0-9a-f]{64})", tail)
        if not hashes:
            raise SbomError("%s: %s==%s has no hash" % (path, name, version))
        norm = re.sub(r"[-_.]+", "-", name).lower()
        yield Component("pkg:pypi/%s@%s" % (norm, version), norm, version, "PyPI" if norm != "carla" else "the CARLA release", use, path,
                        ("%s==%s" % (norm, version), *hashes))


def read_cargo(repo: Path, path: str) -> Iterable[Component]:
    for name, version, rest in re.findall(r'\[\[package\]\]\nname = "([^"]+)"\nversion = "([^"]+)"\n((?:[a-z].*\n)*)', text(repo, path)):
        if "source = " in rest:
            sums = re.findall(r'checksum = "([0-9a-f]{64})"', rest)
            yield Component("pkg:cargo/%s@%s" % (name, version), name, version, "crates.io", "app", path, tuple(sums))


def read_rust_toolchain(repo: Path, path: str) -> Iterable[Component]:
    version = re.findall(r'^channel = "([^"]+)"', text(repo, path), re.M)[0]
    yield Component(generic("rust", version), "rust", version, "static.rust-lang.org", "build", path, (version,))


# What the cockpit app's APK holds; the assistant's build adds the second set. The rest of the metadata is Gradle's own.
PACKAGED = {("org.jetbrains.kotlin", "kotlin-stdlib"), ("org.jetbrains", "annotations")}
ASSISTANT = {"com.google.ai.edge.litertlm:litertlm-android:0.19.1", "com.google.code.gson:gson:2.14.0",
             "com.google.errorprone:error_prone_annotations:2.48.0", "org.jetbrains.kotlin:kotlin-reflect:2.4.0",
             "org.jetbrains.kotlinx:kotlinx-coroutines-android:1.11.0", "org.jetbrains.kotlinx:kotlinx-coroutines-core-jvm:1.11.0"}


def read_gradle_metadata(repo: Path, path: str) -> Iterable[Component]:
    ns = "{https://schema.gradle.org/dependency-verification}"
    for c in ET.fromstring(text(repo, path)).iter(ns + "component"):
        group, name, version = c.attrib["group"], c.attrib["name"], c.attrib["version"]
        sums = [s.attrib["value"] for s in c.iter(ns + "sha256")]
        use = "app" if (group, name) in PACKAGED or "%s:%s:%s" % (group, name, version) in ASSISTANT else \
            "test" if group in ("junit", "org.hamcrest") or name == "litertlm-jvm" else "build"
        yield Component("pkg:maven/%s/%s@%s" % (group, name, version), "%s:%s" % (group, name), version,
                        "Google's Maven repository or Maven Central", use, path, tuple(sums))


def read_gradle_wrapper(repo: Path, path: str) -> Iterable[Component]:
    body = text(repo, path)
    url = re.findall(r"^distributionUrl=(.+)$", body, re.M)[0].replace("\\:", ":")
    version = re.findall(r"gradle-([0-9.]+)-", url)[0]
    yield Component(generic("gradle", version), "gradle", version, url, "build", path,
                    (url, re.findall(r"^distributionSha256Sum=([0-9a-f]{64})$", body, re.M)[0]))


SDK = "the operator's Android SDK"


def read_gradle_script(repo: Path, path: str) -> Iterable[Component]:
    """Coordinates and plugin versions: verification-metadata.xml has them with hashes, so only the build tools are new."""
    body = text(repo, path)
    for version in re.findall(r'buildToolsVersion = "([^"]+)"', body):
        yield Component(generic("android-sdk-build-tools", version), "android-sdk-build-tools", version, SDK, "build", path, ())
    for version in re.findall(r"compileSdk = ([0-9]+)", body):
        yield Component(generic("android-sdk-platform", version), "android-sdk-platform", version, SDK, "build", path, ())


def image(repo_name: str, digest: str, version: str, use: str, path: str, pins: Sequence[str]) -> Component:
    return Component("pkg:oci/%s@%s?repository_url=%s" % (repo_name.split("/")[-1], quote(digest, safe=""), repo_name), repo_name, version,
                     repo_name, use, path, tuple(sorted(set(pins))))


def digests(node: Any) -> List[str]:
    if isinstance(node, dict):
        return [d for v in node.values() for d in digests(v)]
    return re.findall(r"^sha256:[0-9a-f]{64}$", node) if isinstance(node, str) else []


def read_images(repo: Path, path: str) -> Iterable[Component]:
    top = json.loads(text(repo, path))
    entries: List[Tuple[str, Dict[str, Any]]] = []
    for name, node in top.items():
        if isinstance(node, dict):
            entries += [(name, node)] if "repo" in node else [(name, v) for v in node.values() if isinstance(v, dict) and "repo" in v]
    for group, e in entries:
        digest = e.get("index_digest") or e["amd64"]["manifest_digest"]
        yield image(e["repo"], digest, e.get("version") or e["release"],
                    "test" if group in ("test_only", "carla10") else "image", path, [*digests(e), *([e["revision"]] if "revision" in e else [])])
    for e in top["sources"].values():
        yield Component(github(e["url"].replace("raw.githubusercontent", "github"), e["commit"]), "kuksa-csv-provider recorder.py", e["commit"][:12],
                        e["url"], "image", path, (e["url"], e["commit"], e["sha256"]))


def read_dockerfile(repo: Path, path: str) -> Iterable[Component]:
    """FROM lines name images.json's images by digest; adb is the one package a recipe installs."""
    body = text(repo, path)
    for ref in re.findall(r"^FROM[ \t]+(?:--platform=\S+[ \t]+)?(\S+)", body, re.M):
        if "@" not in ref and ref != "scratch" and "{" not in ref:
            raise SbomError("%s: FROM %s has no digest" % (path, ref))
    for url, stamp in re.findall(r"(https://snapshot\.debian\.org/archive/debian/([0-9TZ]+)/)", body):
        installed = " ".join(re.findall(r"apt-get install ([^\\\n]+)", body))
        for name, version in re.findall(r"([a-z0-9.+-]+)=([0-9][0-9A-Za-z:.+~-]*)", installed):
            purl = "pkg:deb/debian/%s@%s?distro=debian-13" % (name, quote(version, safe=":"))
            yield Component(purl, name, version, url, "image", path, (url, stamp))


ACTION = re.compile(r"\buses:[ \t]*([A-Za-z0-9._-]+/[A-Za-z0-9._/-]+)@([A-Za-z0-9._-]+)(?:[ \t]+#[ \t]*(v[0-9.]+))?")
SPEC = re.compile(r"(?<![\w.-])([A-Za-z][A-Za-z0-9._-]*)==([0-9][A-Za-z0-9.]*)")


def read_workflow(repo: Path, path: str) -> Iterable[Component]:
    body = text(repo, path)
    for name, ref, release in set(ACTION.findall(body)):
        purl = "pkg:githubactions/%s@%s" % (name.lower(), release or ref)
        yield Component(purl, name, release or ref, "https://github.com/" + name, "ci", path, ("%s@%s" % (name, ref),))
    for line in body.splitlines():
        if "pip install" in line:
            for name, version in SPEC.findall(line):
                norm = name.lower()
                yield Component("pkg:pypi/%s@%s" % (norm, version), norm, version, "PyPI", "ci", path, ("%s==%s" % (norm, version),))


def read_debs(repo: Path, path: str) -> Iterable[Component]:
    c = constants(repo, path)
    for name, version in c["DEB_SET"]:
        yield Component("pkg:deb/ubuntu/%s@%s?distro=ubuntu-24.04" % (quote(name, safe="+"), quote(version, safe=":")), name, version,
                        "Ubuntu's archive, snapshot " + c["SNAPSHOT"], "app", path, tuple(c["DEBS_SHA256"].values()))


def read_vss(repo: Path, path: str) -> Iterable[Component]:
    c = constants(repo, path)
    yield Component(github(c["ARCHIVE_URL"], c["ARCHIVE_COMMIT"]), "vehicle_signal_specification", c["VSS_TAG"], c["ARCHIVE_URL"], "app", path,
                    (c["ARCHIVE_URL"], c["ARCHIVE_COMMIT"], c["ARCHIVE_SHA256"]))


def read_score(repo: Path, path: str) -> Iterable[Component]:
    url = "https://github.com/eclipse-score/communication"
    pin = constants(repo, path)["PIN"]
    yield Component(github(url, pin), "score_communication", "0.7.0", url, "app", path, (url, pin))


def read_lifecycle(repo: Path, path: str) -> Iterable[Component]:
    url = "https://github.com/eclipse-score/lifecycle"
    pin = constants(repo, path)["PIN"]
    release = re.findall(r"%s\"[ ]+# eclipse-score/lifecycle v([0-9.]+)" % pin, text(repo, path))
    if not release:
        raise SbomError("%s: PIN has no release in its comment" % path)
    yield Component(github(url, pin), "score_lifecycle", release[0], url, "app", path, (url, pin))


def read_assistant_model(repo: Path, path: str) -> Iterable[Component]:
    name, sha = re.findall(r'const val NAME = "([^"]+)"\s+const val SHA256 = "([0-9a-f]{64})"', text(repo, path))[0]
    model = "litert-community/granite-embedding-311m-multilingual-r2"
    yield Component("pkg:huggingface/%s@main#%s" % (model, name), name, "main", "https://huggingface.co/" + model, "app", path, (sha,))


def read_carlaif(repo: Path, path: str) -> Iterable[Component]:
    p = json.loads(text(repo, path))
    commit = p.get("commit") or p["source"]["commit"]
    tree = p.get("tree") or p["source"]["tree"]
    yield Component("pkg:github/autowarefoundation/autoware_universe@%s#simulator/autoware_carla_interface" % commit, "autoware_carla_interface",
                    commit[:12], "https://github.com/autowarefoundation/autoware_universe", "test", path, (commit, tree))


def read_file_pin(name: str, version_key: str, use: str) -> Callable[[Path, str], Iterable[Component]]:
    def read(repo: Path, path: str) -> Iterable[Component]:
        p = json.loads(text(repo, path))
        version = str(p.get(version_key, p["sha256"][:12]))
        yield Component(generic(name, version), name, version, p["url"], use, path,
                        tuple(p[k] for k in ("url", "sums_url", "sha256", "sums_sha256") if k in p))
    return read


def read_git_build(name: str, version: str, use: str) -> Callable[[Path, str], Iterable[Component]]:
    """A shell script that clones one repository and builds it at a commit (or a tag, which is loose)."""
    def read(repo: Path, path: str) -> Iterable[Component]:
        body = text(repo, path)
        url = re.findall(r"https://[a-z.]+/[\w.-]+/[\w.-]+\.git", body)[0]
        commits = re.findall(r"\b[0-9a-f]{40}\b", body)
        purl = github(url, commits[0]) if "github.com" in url and commits else generic(name, version)
        yield Component(purl, name, version, url, use, path, (url, *commits[:1]))
    return read


def read_models(repo: Path, path: str) -> Iterable[Component]:
    for model, name, sha in re.findall(r"^([\w.-]+/[\w.-]+)\|([^|\s]+)\|([0-9a-f]{64})$", text(repo, path), re.M):
        yield Component("pkg:huggingface/%s@main#%s" % (model.lower(), name), name, "main", "https://huggingface.co/" + model, "app", path, (sha,))


def read_layers(repo: Path, path: str) -> Iterable[Component]:
    for line in text(repo, path).splitlines():
        if line and not line.startswith("#"):
            name, url, commit = line.split()
            yield Component(generic(name, commit), name, commit[:12], url, "build", path, (url, commit))


def read_recipe(repo: Path, path: str) -> Iterable[Component]:
    body = text(repo, path)
    name, _, version = Path(path).stem.partition("_")
    values = re.findall(r"\b(?:[0-9a-f]{64}|[0-9a-f]{40})\b", body)
    if values:
        yield Component(generic(name, version), name, version, (re.findall(r'^HOMEPAGE = "([^"]+)"', body, re.M) or ["the recipe"])[0], "image", path,
                        (*values, *URL.findall(body)))


def nothing(repo: Path, path: str) -> Iterable[Component]:
    """A lock-like file whose content other readers cover, or that names no third party."""
    return ()


READERS: List[Tuple[str, Callable[[Path, str], Iterable[Component]]]] = [
    (r"sdv/stack/images\.json", read_images),
    (r"sdv/cpp/build_image\.py", read_debs),
    (r"sdv/vss/generate\.py", read_vss),
    (r"sdv/score/build_score\.py", read_score),
    (r"sdv/score/build_lifecycle\.py", read_lifecycle),
    (r"sdv/aaos/cockpit-app/assistant/.*/Embedder\.kt", read_assistant_model),
    (r"sdv/carlaif/pin\.json", read_carlaif),
    (r"sdv/connector/ca\.json", read_file_pin("amazon-root-ca-1", "version", "image")),
    (r"sdv/sim/python-aarch64\.json", read_file_pin("python-build-standalone", "python_version", "host")),
    (r"orin-native/edge-llm/build-llama\.sh", read_git_build("llama.cpp", "e6ab7c1a4105", "app")),
    (r"orin-native/edge-llm/fetch-models\.sh", read_models),
    (r"orin-native/someip/build-vsomeip\.sh", read_git_build("vsomeip", "3.4.10", "test")),
    (r"ipc-test/qnx-dds-monitor/build-cyclonedds-(l4t|qnx)\.sh", read_git_build("cyclonedds", "11.0.1", "test")),
    (r"scripts/orin/build-qemu-on-orin\.sh", read_git_build("qemu", "11.1.0", "test")),
    (r"(.*/)?layers\.txt", read_layers),
    (r"(.*/)?[^/]+\.bb", read_recipe),
    (r"(.*/)?Cargo\.lock", read_cargo),
    (r"(.*/)?Cargo\.toml", nothing),                 # Cargo.lock beside it is the resolved form
    (r"(.*/)?rust-toolchain\.toml", read_rust_toolchain),
    (r"(.*/)?verification-metadata\.xml", read_gradle_metadata),
    (r"(.*/)?gradle-wrapper\.properties", read_gradle_wrapper),
    (r"(.*/)?[^/]+\.gradle\.kts", read_gradle_script),
    (r"(.*/)?[^/]*Dockerfile[^/]*", read_dockerfile),
    (r"\.github/workflows/[^/]+\.ya?ml", read_workflow),
    (r"(.*/)?(requirements[^/]*|wheel)\.lock", read_requirements),
]


def reader(path: str) -> Optional[Callable[[Path, str], Iterable[Component]]]:
    return next((r for pattern, r in READERS if re.fullmatch(pattern, path)), None)


# --- captures and known.json -----------------------------------------------------------------------------------------

def read_capture(repo: Path, path: str) -> Tuple[Dict[str, str], List[Component]]:
    """A table: a JSON header after '# ', then purl, licence, tab-separated."""
    lines = text(repo, path).splitlines()
    head = json.loads(lines[0][2:])
    out = []
    for line in lines[1:]:
        purl, licence = line.split("\t")
        name, _, version = purl.split("?")[0].split("/", 1)[1].rpartition("@")
        out.append(Component(purl, unquote(name.split("/")[-1]), unquote(version), head["name"], head["use"], path, (), licence))
    return head, out


def known(repo: Path) -> Dict[str, Any]:
    return dict(json.loads(text(repo, "sdv/sbom/known.json")))


def collect(repo: Path = REPO, files: Optional[Sequence[str]] = None) -> List[Component]:
    out: List[Component] = []
    for path in files if files is not None else tracked(repo):
        if SKIP.search(path) and not path.startswith(CAPTURES):
            continue
        if path.startswith(CAPTURES):
            out += read_capture(repo, path)[1]
            continue
        read = reader(path)
        if read:
            try:
                out += list(read(repo, path))
            except (KeyError, IndexError, ValueError) as e:
                raise SbomError("%s: not of the form its reader knows (%s: %s)" % (path, type(e).__name__, e)) from e
    for row in known(repo)["components"]:
        out.append(Component(row.get("purl") or generic(row["name"], row["version"]), row["name"], row["version"], row["source"], row["use"],
                             row["file"], tuple(row.get("pins", ())), row["licence"]))
    return out


# --- the shapes of a pin ---------------------------------------------------------------------------------------------

URL = re.compile(r"https://(?:[^\s\"'`<>|\\)}]+?\.git\b|github\.com/[\w.-]+/[\w.-]+/(?:releases/download|archive)/[^\s\"'`<>|)}]+|"
                 r"raw\.githubusercontent\.com/[^\s\"'`<>|)}]+|huggingface\.co/[^\s\"'`<>|)}$]+|snapshot\.(?:debian|ubuntu)\.[^\s\"'`<>|)}%]+|"
                 r"git\.[a-z]+\.org/[\w./-]+|[^\s\"'`<>|\\)}%]+\.(?:tar\.gz|tar\.xz|tgz|zip|img|iso|pem|whl|deb|jar|run))")
COMMIT = re.compile(r"(?i)(?:commit|\bpin|revision|\btree|\bref|srcrev|https://\S+)\W{0,12}(?:\$?\{?\w*:?-?)?[\"' ]{0,3}\b([0-9a-f]{40})\b")


def pins(path: str, body: str) -> Set[Tuple[str, str]]:
    """Every (kind, value) in the body that has a pin's shape."""
    out = {("image", d) for d in re.findall(r"[a-z0-9][\w./-]+@(sha256:[0-9a-f]{64})", body)}
    out |= {("image", d) for d in re.findall(r'"(?:index_digest|amd64_manifest|arm64_manifest|manifest_digest)": *"(sha256:[0-9a-f]{64})"', body)}
    out |= {("wheel", h) for h in re.findall(r"--hash=sha256:([0-9a-f]{64})", body)}
    out |= {("checksum", h) for h in re.findall(r"(?i)(?:sha256sum|checksum|sha256 value|archive_sha256)\W{1,6}([0-9a-f]{64})\b", body)}
    if path.endswith(".kt"):
        out |= {("checksum", h) for h in re.findall(r'\bSHA256 = "([0-9a-f]{64})"', body)}
    out |= {("action", "%s@%s" % a[:2]) for a in ACTION.findall(body)}
    out |= {("url", u) for u in URL.findall(body)}
    if not path.endswith(("pin.json", "dbc-sources.json")) or '"commit"' in body and "dbc" not in path:
        out |= {("commit", c) for c in COMMIT.findall(body) if set(c) != {"0"}}
    if LOCKLIKE.search(path) or "pip install" in body:
        lines = body.splitlines() if LOCKLIKE.search(path) else [ln for ln in body.splitlines() if "pip install" in ln]
        out |= {("package", "%s==%s" % (re.sub(r"[-_.]+", "-", n).lower(), v)) for ln in lines if not ln.lstrip().startswith("#")
                for n, v in SPEC.findall(ln)}
    return out


def problems(repo: Path = REPO, files: Optional[Sequence[str]] = None) -> List[str]:
    """What the list lacks: lock files without a reader, pins no component carries, tables of a pin that moved."""
    files = list(files if files is not None else tracked(repo))
    k = known(repo)
    comps = collect(repo, files)
    held = {p for c in comps for p in c.pins} | set(k["left_out"])
    bad = []
    for path in files:
        if SKIP.search(path):
            continue
        if LOCKLIKE.search(path) and reader(path) is None:
            bad.append("%s: a lock-like file no reader knows" % path)
        for kind, value in sorted(pins(path, text(repo, path))):
            if value not in held:
                bad.append("%s: %s %s is not in the list" % (path, kind, value))
    covered = set()
    for path in files:
        if path.startswith(CAPTURES):
            of = read_capture(repo, path)[0]["of"]
            covered.add(of)
            if of not in held:
                bad.append("%s: read for %s, which no file pins any more" % (path, of))
    for c in comps:
        if c.purl.startswith("pkg:oci/") and not covered.intersection(c.pins) and not set(k["no_table"]).intersection(c.pins):
            bad.append("%s: the image %s has no table of its packages" % (c.file, c.name))
        if not licence(c, k) and c.use != "image":
            bad.append("%s: %s has no licence in known.json" % (c.file, c.purl))
    return bad


def loose(repo: Path = REPO, files: Optional[Sequence[str]] = None) -> List[str]:
    """References whose content can change under the same name."""
    out = []
    for path in files if files is not None else tracked(repo):
        if SKIP.search(path):
            continue
        for n, line in enumerate(text(repo, path).splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for name, ref, _ in ACTION.findall(line):
                if not re.fullmatch(r"[0-9a-f]{40}", ref):
                    out.append("%s:%d: action %s by the tag %s" % (path, n, name, ref))
            if "pip install" in line and SPEC.search(line) and "--require-hashes" not in line:
                out.append("%s:%d: pip install without hashes" % (path, n))
            if re.search(r"runs-on:.*latest", line):
                out.append("%s:%d: %s" % (path, n, line.strip()))
            if re.search(r"huggingface\.co/\S+/resolve/main/", line):
                out.append("%s:%d: a model from the branch main (its sha256 is checked)" % (path, n))
            if re.search(r"/(current|latest|nightly)/", line) and URL.search(line):
                out.append("%s:%d: a download whose content moves" % (path, n))
            if re.search(r"git clone\b.*\.git\b", line) and not re.search(r"\b[0-9a-f]{40}\b", text(repo, path)):
                out.append("%s:%d: a clone with no commit to check it against" % (path, n))
            if re.search(r"apt-get install\s+-", line) and "echo" not in line and not re.search(r"\w=(\d|%s)", line):
                out.append("%s:%d: apt-get install without a version" % (path, n))
    return out


# --- the output ------------------------------------------------------------------------------------------------------

def licence(c: Component, k: Dict[str, Any]) -> str:
    table: Dict[str, str] = k["licences"]
    bare = c.purl.split("?")[0].split("#")[0]
    return c.licence or table.get(bare) or table.get(bare.rpartition("@")[0]) or ""


def document(comps: Sequence[Component], k: Dict[str, Any]) -> str:
    merged: Dict[str, List[Component]] = {}
    for c in comps:
        merged.setdefault(c.purl, []).append(c)
    rows = []
    for purl in sorted(merged):
        group = merged[purl]
        c = group[0]
        lic = next((x for x in (licence(g, k) for g in group) if x), "")
        spdx = bool(re.fullmatch(r"[A-Za-z0-9.+() -]+", lic)) and bool(re.fullmatch(r"[A-Z0-9][\w.+-]*( (AND|OR|WITH) [\w.+()-]+)*", lic))
        row: Dict[str, Any] = {"type": "container" if purl.startswith("pkg:oci/") else "library", "name": c.name, "version": c.version, "purl": purl}
        if lic:
            row["licenses"] = [{"expression": lic}] if spdx else [{"license": {"name": lic}}]
        # A table's rows share their source and use, and its header holds both.
        own = [g for g in group if not g.file.startswith(CAPTURES)]
        props = [("sdv:source", s) for s in sorted({g.source for g in own})] + [("sdv:use", u) for u in sorted({g.use for g in own})]
        props += [("sdv:file", f) for f in sorted({g.file for g in group})] + [("sdv:pin", p) for p in sorted({p for g in group for p in g.pins})]
        row["properties"] = [{"name": n, "value": v} for n, v in props]
        rows.append("  " + json.dumps(row, ensure_ascii=True))
    head = {"$schema": "http://cyclonedx.org/schema/bom-1.6.schema.json", "bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": {"type": "application", "bom-ref": "sdv-platform", "name": "sdv-platform"}}}
    return json.dumps(head, indent=1)[:-2] + ',\n "components": [\n' + ",\n".join(rows) + "\n ]\n}\n"


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("write", "check", "loose"):
        print(str(__doc__).split("\n\n")[1], file=sys.stderr)
        return 2
    try:
        if argv[0] == "loose":
            print("\n".join(loose()))
            return 0
        doc = document(collect(), known(REPO))
        if argv[0] == "write":
            (HERE / OUT).write_bytes(doc.encode("ascii"))
        bad = problems()
        if not (HERE / OUT).is_file() or (HERE / OUT).read_bytes() != doc.encode("ascii"):
            bad.append("%s is stale: run sbom.py write" % OUT)
    except SbomError as e:
        bad = [str(e)]
    for b in bad:
        print("sbom: " + b, file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
