"""sdv/sbom: the list of third-party software holds every pin of the tree, and its check notices a pin it lacks."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
HEX = "0123456789abcdef" * 4


def load(name):
    spec = importlib.util.spec_from_file_location("sdv_sbom_" + name, REPO / "sdv" / "sbom" / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


sbom = load("sbom")
lookup = load("lookup")


@pytest.fixture()
def tree(tmp_path):
    """A small tree: put(path, text) writes a file, bad() is what the check says of all of them."""
    class Tree:
        files = []

        def put(self, path, body):
            (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / path).write_bytes(body.encode("utf-8"))
            self.files = sorted({*self.files, path})

        def known(self, **over):
            base = {"components": [], "licences": {"pkg:pypi/left": "MIT"}, "left_out": {}, "no_table": {}}
            self.put("sdv/sbom/known.json", json.dumps({**base, **over}))

        def bad(self):
            return sbom.problems(tmp_path, self.files)

        def loose(self):
            return sbom.loose(tmp_path, self.files)

        def collect(self):
            return sbom.collect(tmp_path, self.files)

    t = Tree()
    t.known()
    return t


def test_the_list_holds_every_pin_of_the_tree_and_is_current(capsys):
    assert sbom.main(["check"]) == 0, capsys.readouterr().err


def test_the_list_names_what_the_pin_files_name():
    comps = {c["purl"]: c for c in json.loads((REPO / "sdv/sbom/sbom.cdx.json").read_text(encoding="ascii"))["components"]}
    grpc = comps["pkg:pypi/grpcio@1.84.0"]
    assert grpc["licenses"] == [{"expression": "Apache-2.0"}]
    files = {p["value"] for p in grpc["properties"] if p["name"] == "sdv:file"}
    assert {"sdv/bridge/requirements.lock", "sdv/bridge/requirements.aarch64.lock"} <= files
    assert "pkg:github/eclipse-score/communication@e4fba937dbd9882455b42da53c331221581138e2" in comps
    assert "pkg:github/eclipse-score/lifecycle@f7b11caa0be010d32376f1467e2a78e7aae4426b" in comps
    assert "pkg:bazel/flatbuffers@25.12.19.bcr.1" in comps
    assert "pkg:maven/junit/junit@4.13.2" in comps
    assert any(p.startswith("pkg:deb/debian/docker-ce@") for p in comps)


def test_our_own_images_and_binaries_moving_needs_only_a_new_write_and_the_apk_s_packages_are_named_in_the_metadata():
    """A rebuild moves the ids of what the project built itself: no pin of a third party, so no reader or table to change."""
    path = "sdv/stack/images.json"
    top = json.loads((REPO / path).read_text(encoding="utf-8"))
    moved = json.dumps(top)
    for group in ("bridge", "bridgecpp", "connector", "rosvss", "cppbuild"):
        for value in re.findall(r'"(?:id|config_digest|sha256|sources_sha256|binary_sha256)": "(?:sha256:)?([0-9a-f]{64})"', json.dumps(top[group])):
            moved = moved.replace(value, value[::-1])
    assert moved != json.dumps(top)
    assert sbom.pins(path, moved) == sbom.pins(path, json.dumps(top))
    metadata = "sdv/aaos/cockpit-app/gradle/verification-metadata.xml"
    named = {"%s:%s" % (c.name, c.version) for c in sbom.read_gradle_metadata(REPO, metadata)}
    assert sbom.ASSISTANT <= named


def test_a_wheel_is_read_with_its_hash_and_one_without_is_refused(tree):
    tree.put("a/requirements.lock", "Left==1.2 \\\n    --hash=sha256:%s\n    # left-1.2.whl\n" % HEX)
    (c,) = tree.collect()
    assert (c.purl, c.pins) == ("pkg:pypi/left@1.2", ("left==1.2", HEX))
    assert tree.bad() == []
    tree.put("a/requirements.lock", "left==1.2\n")
    with pytest.raises(sbom.SbomError, match="no hash"):
        tree.collect()


@pytest.mark.parametrize("path, body, said", [
    ("run.sh", "docker run example.org/x/y@sha256:%s\n" % HEX, "image sha256:"),
    ("run.sh", "curl -O https://example.org/tool-1.2.tar.gz\n", "url https://example.org/tool-1.2.tar.gz"),
    ("run.sh", "git clone https://example.org/x/y.git\n", "url https://example.org/x/y.git"),
    ("run.sh", 'TOOL_COMMIT="${TOOL_COMMIT:-%s}"\n' % HEX[:40], "commit " + HEX[:40]),
    ("run.sh", "pip install left==1.2\n", "package left==1.2"),
    ("a/Model.kt", 'const val SHA256 = "%s"\n' % HEX, "checksum " + HEX),
    ("web/package-lock.json", "{}\n", "no reader knows"),
    ("MODULE.bazel", "bazel_dep(name = 'x', version = '1')\n", "no reader knows"),
])
def test_a_pin_the_list_lacks_fails_the_check(tree, path, body, said):
    tree.put(path, body)
    assert len(tree.bad()) == 1 and said in tree.bad()[0]


def test_a_new_action_is_listed_and_needs_a_licence(tree):
    tree.put(".github/workflows/a.yml", "    - uses: some/action@v1\n")
    assert [c.purl for c in tree.collect()] == ["pkg:githubactions/some/action@v1"]
    assert len(tree.bad()) == 1 and "no licence" in tree.bad()[0]
    tree.put(".github/workflows/a.yml", "    - uses: some/action@%s  # v1.2.3\n" % HEX[:40])
    (c,) = tree.collect()
    assert (c.purl, c.pins) == ("pkg:githubactions/some/action@v1.2.3", ("some/action@" + HEX[:40],))


def test_a_left_out_pin_passes(tree):
    tree.put("run.sh", "curl -O https://example.org/tool.zip\n")
    tree.known(left_out={"https://example.org/tool.zip": "a reason"})
    assert tree.bad() == []


def test_a_base_image_by_its_tag_is_refused(tree):
    tree.put("Dockerfile", "FROM python:3.12\n")
    with pytest.raises(sbom.SbomError, match="no digest"):
        tree.collect()


def images(digest):
    entry = {"repo": "example.org/x", "version": "1", "index_digest": digest}
    return json.dumps({"upstream": {"x": entry}, "sources": {}})


def test_an_image_needs_a_table_and_a_moved_pin_a_new_one(tree):
    old, new = "sha256:" + HEX, "sha256:" + HEX[::-1]
    tree.put("sdv/stack/images.json", images(old))
    assert len(tree.bad()) == 1 and "no table" in tree.bad()[0]
    tree.put("sdv/sbom/captures/x.tsv", '# {"name": "x", "use": "image", "of": "%s"}\npkg:deb/debian/libx@1%%2B2?arch=arm64\tMIT\n' % old)
    assert tree.bad() == []
    assert [(c.name, c.version, c.licence) for c in tree.collect() if c.purl.startswith("pkg:deb")] == [("libx", "1+2", "MIT")]
    tree.put("sdv/stack/images.json", images(new))
    assert any("no file pins any more" in b for b in tree.bad()) and any("no table" in b for b in tree.bad())


def test_loose_names_what_can_move_and_not_what_is_fixed(tree):
    flow = ".github/workflows/a.yml"
    tree.put(flow, "    runs-on: ubuntu-latest\n    - uses: a/b@v1\n    - uses: a/c@%s\n    - run: pip install left==1.2\n" % HEX[:40])
    tree.put("a.sh", "apt-get install -y thing\napt-get install -y thing=1.2\n# apt-get install -y other\n")
    assert [x.split(": ", 1)[0] for x in tree.loose()] == [flow + ":1", flow + ":2", flow + ":4", "a.sh:1"]


def test_a_table_from_an_image_root(tmp_path):
    for path, body in {
        "etc/os-release": 'ID=ubuntu\nVERSION_ID="24.04"\n',
        "var/lib/dpkg/status": "Package: libx1\nStatus: install ok installed\nArchitecture: arm64\nSource: x (1.2-3)\nVersion: 1:1.2-3+b1\n\n"
                               "Package: gone\nStatus: deinstall ok config-files\nArchitecture: arm64\nVersion: 1\n",
        "usr/share/doc/libx1/copyright": "Files: *\nLicense: MIT\n",
        "usr/lib/python3/dist-packages/Left_Pad-1.0.dist-info/METADATA": "Name: Left_Pad\nVersion: 1.0\nLicense-Expression: MIT\n\nName: no\n",
    }.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(body.encode())
    assert lookup.table(str(tmp_path), "n", "image", "p").splitlines() == [
        '# {"name": "n", "use": "image", "of": "p"}',
        "pkg:deb/ubuntu/libx1@1%3A1.2-3%2Bb1?arch=arm64&distro=ubuntu-24.04&upstream=x%401.2-3\tMIT",
        "pkg:pypi/left-pad@1.0\tMIT"]


def test_a_question_holds_the_package_and_nothing_else():
    assert lookup.question("pkg:pypi/left@1.2") == {"package": {"purl": "pkg:pypi/left@1.2"}}
    assert lookup.question("pkg:githubactions/a/b@v4") == {"package": {"ecosystem": "GitHub Actions", "name": "a/b"}, "version": "4"}
    assert lookup.question("pkg:github/a/b@" + HEX[:40]) == {"commit": HEX[:40]}
