"""sw_ident.py (sdv/ota): which software the boards run, against the signed statements they keep.

Three boards are played by the tool's own shell text, run by `sh` on this host over a stand-in docker, getprop and verifier
and files in a temporary directory; the statements are signed with keys made there. Held: the verdict of each part for a
known state of the boards, that a part nobody could read is never a match, that no output names how a board is reached, and
that nothing on a board is changed.

Does not demonstrate: ssh, adb, a board, or an OBD connector. Every value is made up.
"""
import hashlib
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

import test_sdv_ota_release as base

_saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdv" / "ota"))
import ota_lite  # noqa: E402
import ota_update  # noqa: E402
import release  # noqa: E402
import sw_ident  # noqa: E402
sys.dont_write_bytecode = _saved

pytestmark = [base.needs_openssl, pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the boards' shell is run by sh")]
REPO = Path(__file__).resolve().parents[1]
pinned = sw_ident.pinned
A, B, OTHER = ("sha256:" + c * 64 for c in "abc")
SECRET = "root@192.0.2.20"
DOCKER = """#!/bin/sh
[ -e "$0.down" ] && exit 1
case "$1" in ps) cut -d' ' -f1 "$0.rows" ;; inspect) grep "^$4 " "$0.rows" | sed 's/^[^ ]* /container /' ;; esac
"""


def sh(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


class Boards:
    """The Orin, the Pi 4's guest and the Pi 5, each a directory; `reach` puts its stand-ins first in PATH."""

    def __init__(self, tmp: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp
        self.key = tmp / "k.pem"
        base._openssl("genpkey", "-algorithm", "ed25519", "-out", str(self.key))
        self.pub = tmp / "k.pub.pem"
        base._openssl("pkey", "-in", str(self.key), "-pubout", "-out", str(self.pub))
        self.pin = release.key_pin(self.pub)
        self.pi5 = tmp / "pi5-root"
        monkeypatch.setattr(sw_ident, "PI5_ROOT", str(self.pi5))
        monkeypatch.setattr(sw_ident, "PI5_VERIFIER", str(tmp / "pi5" / "verify"))
        boards = []
        for name, role in (("Orin", "orin"), ("Pi 4 guest", "pi4-linux")):
            d = tmp / role
            (d / "state").mkdir(parents=True)
            sh(d / "docker", DOCKER)
            self.runs(role, A)
            self.keep(role, {A: self.signed(image_id=A, host_role=role)})
            boards.append({"name": name, "kind": "ota-lite", "state": str(d / "state"), "reach": self.reach(d)})
        d = tmp / "pi5"
        d.mkdir()
        sh(d / "getprop", "#!/bin/sh\necho maker/product/device:15/ID/1:userdebug/test-keys\n")
        sh(d / "pm", "#!/bin/sh\n[ \"$*\" = 'path sdv.cockpit' ] && [ ! -e \"$0.none\" ] && echo package:%s\n" % (d / "base.apk"))
        sh(d / "dumpsys", "#!/bin/sh\necho '    versionName=0.1'\n")
        sh(d / "pidof", "#!/bin/sh\n[ ! -e \"$0.none\" ]\n")
        (d / "base.apk").write_bytes(b"an app")
        sh(d / "verify", "#!/bin/sh\n[ \"$1 $2\" = 'verify b' ] && [ ! -e \"$0.no\" ]\n")
        self.slot(self.signed(image_id=B, rxswin=[{"regulation": "R79", "code": ""}, {"regulation": "R13", "code": "R13-X"}],
                              compat={"ota_lite_min": "1.2.0"}))
        boards.append({"name": "Pi 5", "kind": "pi5", "reach": self.reach(d)})
        self.program = tmp / "program"
        self.program.write_bytes(b"made up")
        boards.append({"name": "Pi 4 host", "kind": "files", "files": [str(self.program)], "reach": []})
        self.config = {"format": 1, "boards": boards}

    @staticmethod
    def reach(d: Path) -> list:
        """The shell line comes last, as with ssh and adb; SECRET stands for the address that no output may name."""
        return ["sh", "-c", 'PATH="%s:$PATH"; shift; eval "$1"' % d, "x", SECRET]

    def signed(self, **over: Any) -> Any:
        st = json.loads((base.FIX / "statement.json").read_text(encoding="utf-8"))
        compat = dict(st["compat"], **over.pop("compat", {}))
        if over.get("host_role") == "pi4-linux":
            compat = {k: v for k, v in compat.items() if k != "l4t"}
            compat["ota_lite_min"] = "1.2.0"
        data = release.canonical(dict(st, compat=compat, **over))
        return data, release.sign_bytes(data, self.key)

    def runs(self, role: str, image: Optional[str]) -> None:
        app = "" if image is None else "1 /sdv-ota-app sha256:%s %s\n" % ("0" * 64, image)
        (self.tmp / role / "docker.rows").write_text(app + "2 /sdv-stack-databroker %s -\n" % OTHER, encoding="utf-8")

    def keep(self, role: str, images: Dict[str, Any]) -> None:
        (self.tmp / role / "state" / "identity.json").write_bytes(ota_update.identity_bytes(images))

    def slot(self, signed: Any) -> None:
        (self.pi5 / "b").mkdir(parents=True, exist_ok=True)
        for name, data in zip(("statement.json", "statement.sig"), signed):
            (self.pi5 / "b" / name).write_bytes(data)
        if not (self.pi5 / "current").is_symlink():
            (self.pi5 / "current").symlink_to("b")

    def read(self, capsys: Any, *more: str) -> Any:
        f = self.tmp / "boards.json"
        f.write_text(json.dumps(self.config), encoding="utf-8")
        rc = sw_ident.main(["--config", str(f), "--release-key", str(self.pub), "--pin", self.pin, *more])
        got = capsys.readouterr()
        assert SECRET not in got.out + got.err
        return rc, got.out if not more else {(b["board"], p["part"]): p for b in json.loads(got.out)["boards"] for p in b["parts"]}


@pytest.fixture
def boards(tmp_path, monkeypatch):
    return Boards(tmp_path, monkeypatch)


def verdicts(got: Dict[Any, Any]) -> Dict[Any, str]:
    return {k: p["verdict"] for k, p in got.items()}


def test_every_part_is_read_and_held_to_its_statement(boards, capsys):
    before = {p: p.read_bytes() for p in boards.tmp.rglob("*") if p.is_file()}
    rc, got = boards.read(capsys, "--json")
    assert rc == 0 and verdicts(got) == {
        ("Orin", "app"): "match", ("Orin", "container sdv-stack-databroker"): "no statement",
        ("Pi 4 guest", "app"): "match", ("Pi 4 guest", "container sdv-stack-databroker"): "no statement",
        ("Pi 5", "vendor copy"): "match", ("Pi 5", "system image"): "no statement", ("Pi 5", "cockpit app"): "no statement",
        ("Orin", "the system below the containers"): "not known", ("Pi 4 guest", "the system below the containers"): "not known",
        ("Pi 5", "the firmware"): "not known", ("Pi 4 host", str(boards.program)): "no statement"}
    app = got["Orin", "app"]
    assert (app["version"], app["digest"], app["sequence"], app["test"], app["rxswin"]) == ("hard-brake-hazard 2.0.0", A, 7, False, [])
    data = ota_update.parse_identity((boards.tmp / "orin" / "state" / "identity.json").read_bytes())[A][0]
    assert app["statement"] == "sha256:" + hashlib.sha256(data).hexdigest()
    assert got["Orin", "container sdv-stack-databroker"]["digest"] == OTHER
    assert got["Pi 4 host", str(boards.program)]["digest"] == "sha256:" + hashlib.sha256(b"made up").hexdigest()
    assert {p: p.read_bytes() for p in before} == before


def test_the_text_says_that_no_rxswin_is_assigned(boards, capsys):
    rc, text = boards.read(capsys)
    assert rc == 0 and text.count("RXSWIN: none assigned") == 2 and "RXSWIN: R79 none assigned; R13 R13-X" in text
    assert text.splitlines()[-1] == "3 match, 0 differs, 5 no statement, 0 not read, 3 not known" and "userdebug" not in text


def _image_changed(b): b.runs("orin", OTHER)
def _no_statement_kept(b): b.keep("orin", {})
def _never_updated(b): (b.tmp / "orin" / "state" / "identity.json").unlink()
def _no_app(b): b.runs("orin", None)
def _docker_down(b): (b.tmp / "orin" / "docker.down").write_text("")
def _label_missing(b): b.runs("orin", "-")
def _another_image_named(b): b.keep("orin", {A: b.signed(image_id=B)})


def _byte_changed(b):
    data, sig = b.signed(image_id=A)
    b.keep("orin", {A: (data.replace(b'"2.0.0"', b'"2.0.1"'), sig)})


def _another_key(b):
    base._openssl("genpkey", "-algorithm", "ed25519", "-out", str(b.key))
    b.keep("orin", {A: b.signed(image_id=A)})


@pytest.mark.parametrize("change, verdict, rc", [
    (_image_changed, "differs", 1), (_byte_changed, "differs", 1), (_another_key, "differs", 1), (_another_image_named, "differs", 1),
    (_label_missing, "differs", 1), (_no_statement_kept, "no statement", 0), (_never_updated, "no statement", 0),
    (_no_app, "not read", 1), (_docker_down, "not read", 1)])
def test_an_app_that_is_not_the_signed_one_is_no_match(boards, capsys, change, verdict, rc):
    change(boards)
    got_rc, got = boards.read(capsys, "--json")
    assert (got_rc, got["Orin", "app"]["verdict"]) == (rc, verdict) and got["Pi 4 guest", "app"]["verdict"] == "match"


def _files_refused(b): (b.tmp / "pi5" / "verify.no").write_text("")
def _system_payload(b): (b.pi5 / "current").unlink()
def _no_signature(b): (b.pi5 / "b" / "statement.sig").unlink()
def _pi5_byte(b): (b.pi5 / "b" / "statement.sig").write_bytes(b"\0" * 64)


@pytest.mark.parametrize("change, verdict", [
    (_files_refused, "differs"), (_pi5_byte, "differs"), (_system_payload, "no statement"), (_no_signature, "not read")])
def test_the_pi_5s_copy(boards, capsys, change, verdict):
    change(boards)
    assert boards.read(capsys, "--json")[1]["Pi 5", "vendor copy"]["verdict"] == verdict


@pytest.mark.parametrize("reach", [["false"], ["/nonexistent/ssh", SECRET], ["sh", "-c", "echo kernel x"], ["sh", "-c", "eval \"$0\"; exit 255"]])
def test_a_board_that_gives_no_whole_answer_is_not_read(boards, capsys, reach):
    boards.config["boards"][2]["reach"] = reach
    rc, got = boards.read(capsys, "--json")
    assert rc == 1 and got["Pi 5", "the board"]["verdict"] == "not read" and got["Orin", "app"]["verdict"] == "match"


def test_a_file_that_is_missing_and_a_build_without_a_name_are_not_read(boards, capsys):
    boards.program.unlink()
    sh(boards.tmp / "pi5" / "getprop", "#!/bin/sh\nexit 1\n")
    rc, got = boards.read(capsys, "--json")
    assert rc == 1 and got["Pi 4 host", str(boards.program)]["verdict"] == got["Pi 5", "system image"]["verdict"] == "not read"


@pytest.mark.parametrize("key, value", [("kind", "other"), ("state", "relative"), ("state", "/a b"), ("state", "/a;reboot"), ("name", ""),
                                        ("name", "Pi 5"), ("reach", "ssh " + SECRET), ("files", ["/x$(reboot)"]),
                                        ("running", ["/x$(reboot)"]), ("running", ["/opt/"]), ("more", 1)])
def test_a_config_off_its_form_reads_nothing_and_shows_no_value(boards, capsys, key, value):
    boards.config["boards"][0][key] = value
    f = boards.tmp / "boards.json"
    f.write_text(json.dumps(boards.config), encoding="utf-8")

    def run(argv):
        raise AssertionError("a board was asked")
    assert sw_ident.main(["--config", str(f), "--release-key", str(boards.pub), "--pin", boards.pin], run) == 2
    err = capsys.readouterr().err
    assert "refused" in err and SECRET not in err and "reboot" not in err


def test_the_cockpit_app_has_its_version_and_digest(boards, capsys):
    app = boards.read(capsys, "--json")[1]["Pi 5", "cockpit app"]
    assert (app["version"], app["digest"], app["note"]) == ("sdv.cockpit 0.1", "sha256:" + hashlib.sha256(b"an app").hexdigest(), None)
    (boards.tmp / "pi5" / "pidof.none").write_text("")
    assert boards.read(capsys, "--json")[1]["Pi 5", "cockpit app"]["note"] == "it does not run now"
    (boards.tmp / "pi5" / "pm.none").write_text("")
    rc, got = boards.read(capsys, "--json")
    assert rc == 1 and (got["Pi 5", "cockpit app"]["verdict"], got["Pi 5", "cockpit app"]["note"]) == ("not read", "it is not installed")
    gradle = (REPO / "sdv" / "aaos" / "cockpit-app" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert 'applicationId = "%s"' % sw_ident.COCKPIT_APP in gradle


def test_a_board_that_nothing_here_can_ask_is_listed_as_not_known(boards, capsys):
    boards.config["boards"][1]["reach"] = None
    rc, got = boards.read(capsys, "--json")
    assert rc == 0 and got["Pi 4 guest", "the board"]["verdict"] == "not known" and got["Orin", "app"]["verdict"] == "match"


@pytest.fixture
def folder(tmp_path):
    """Programs that run from one folder: a binary, a python script with a version, a shell script."""
    d = tmp_path / "deploy"
    (d / "bin").mkdir(parents=True)
    shutil.copy("/bin/sleep", d / "bin" / "sdv-hold")
    (d / "ota_lite.py").write_text('OTA_LITE_VERSION = "9.8.7"\nimport time\ntime.sleep(300)\n', encoding="utf-8")
    (d / "loop.sh").write_text("while :; do sleep 1; done\n", encoding="utf-8")
    time.sleep(2.1)                 # a start is known to the second
    run = [subprocess.Popen(argv) for argv in ([str(d / "bin" / "sdv-hold"), "300"], [sys.executable, "-B", str(d / "ota_lite.py"), "run"],
                                               ["/bin/sh", str(d / "loop.sh")], ["/bin/sh", "-c", "sleep 300; :", str(d / "no-program")])]
    yield d
    for p in run:
        p.kill()
        p.wait()


def _of(boards: Any, capsys: Any, d: Path) -> Any:
    boards.config["boards"][3]["running"] = [str(d)]
    rc, got = boards.read(capsys, "--json")
    return rc, {k[1]: p for k, p in got.items() if k[0] == "Pi 4 host" and k[1] != str(boards.program)}


def test_a_running_program_is_known_by_the_bytes_that_run(boards, capsys, folder, monkeypatch, tmp_path):
    sleep, digest = Path("/bin/sleep").read_bytes(), lambda b: "sha256:" + hashlib.sha256(b).hexdigest()
    pins = tmp_path / "images.json"
    pins.write_text(json.dumps({"cppbuild": {"binaries": {"arm64": {"sdv-hold": {
        "sha256": hashlib.sha256(sleep).hexdigest(), "sources_sha256": "d" * 64}}}}}), encoding="utf-8")
    whole = sw_ident.pinned()
    monkeypatch.setattr(sw_ident, "pinned", lambda: {**whole, **pinned(pins)})
    rc, got = _of(boards, capsys, folder)
    assert rc == 0 and verdicts(got) == dict.fromkeys(["bin/sdv-hold", "ota_lite.py", "loop.sh"], "no statement")
    assert (got["bin/sdv-hold"]["digest"], got["bin/sdv-hold"]["version"]) == (digest(sleep), "sdv-hold, sources " + "d" * 16)
    script = (folder / "ota_lite.py").read_bytes()
    assert (got["ota_lite.py"]["digest"], got["ota_lite.py"]["version"]) == (digest(script), "ota_lite.py 9.8.7")
    assert got["loop.sh"]["version"] is None
    # the files are replaced while the programs run: the binary's running bytes are still read, the script's are lost
    new = tmp_path / "new"
    new.write_bytes(b"another build")
    new.replace(folder / "bin" / "sdv-hold")
    (folder / "ota_lite.py").write_text('OTA_LITE_VERSION = "9.9.9"\n', encoding="utf-8")
    rc, got = _of(boards, capsys, folder)
    assert rc == 0 and got["bin/sdv-hold"]["digest"] == digest(sleep) and "replaced" in got["bin/sdv-hold"]["note"]
    assert (got["ota_lite.py"]["verdict"], got["ota_lite.py"]["digest"], got["ota_lite.py"]["version"]) == ("not known", None, None)
    assert got["loop.sh"]["verdict"] == "no statement"


@pytest.fixture
def scripts(tmp_path):
    """Scripts whose file cannot be named for sure: through a link, in a folder that is replaced, by a short name, as a module."""
    d = tmp_path / "scripts"
    text = 'A_VERSION = "%s"\nimport time\ntime.sleep(300)\n'
    for where, version in (("v1", "1.0.0"), ("v2", "2.0.0"), ("repo", "1.0.0"), ("repo.new", "2.0.0"), ("whole", "1.0.0"), (".", "1.0.0")):
        (d / where).mkdir(parents=True, exist_ok=True)
        (d / where / "a.py").write_text(text % version, encoding="utf-8")
    (d / "current").symlink_to("v1")
    time.sleep(2.1)
    py = [sys.executable, "-B"]
    run = [subprocess.Popen(argv, cwd=str(cwd)) for argv, cwd in (
        ([*py, str(d / "current" / "a.py")], "/"), ([*py, str(d / "repo" / "a.py")], "/"), ([*py, "-W", "ignore", str(d / "whole" / "a.py")], "/"),
        ([*py, "a.py"], d), ([*py, "-m", "v2.a"], d))]
    time.sleep(1)
    yield d
    for p in run:
        p.kill()
        p.wait()


def test_a_script_whose_file_is_not_sure_is_not_known(boards, capsys, scripts):
    rc, got = _of(boards, capsys, scripts)
    assert rc == 0 and verdicts(got) == {"current/a.py": "not known", "repo/a.py": "no statement", "whole/a.py": "no statement",
                                         "a.py": "not known", "v2.a": "not known"}
    assert got["whole/a.py"]["version"] == "a.py 1.0.0"
    time.sleep(1.1)
    (scripts / "repo").rename(scripts / "repo.old")
    (scripts / "repo.new").rename(scripts / "repo")
    got = _of(boards, capsys, scripts)[1]
    assert (got["repo/a.py"]["verdict"], got["repo/a.py"]["version"], got["repo/a.py"]["digest"]) == ("not known", None, None)


def test_a_file_written_in_the_second_of_the_start_is_not_sure(boards, capsys, tmp_path):
    f = tmp_path / "one" / "a.py"
    f.parent.mkdir()
    f.write_text('A_VERSION = "1.0.0"\nimport time\ntime.sleep(300)\n', encoding="utf-8")
    p = subprocess.Popen([sys.executable, "-B", str(f)])
    try:
        ticks = int(Path("/proc/%d/stat" % p.pid).read_text(encoding="ascii").rsplit(") ", 1)[1].split()[19])
        btime = int(next(ln for ln in Path("/proc/stat").read_text(encoding="ascii").splitlines() if ln.startswith("btime ")).split()[1])
        time.sleep(0.3)
        got = _of(boards, capsys, f.parent)[1]["a.py"]
        if int(f.stat().st_ctime) == btime + ticks // 100:
            assert got["verdict"] == "not known"
    finally:
        p.kill()
        p.wait()


def test_a_folder_from_which_nothing_runs_is_not_read(boards, capsys, tmp_path):
    rc, got = _of(boards, capsys, tmp_path / "empty")
    assert rc == 1 and [(p["verdict"], p["note"]) for p in got.values()] == [("not read", "none runs from there")]


def test_the_pinned_digests_have_the_names_of_images_json(tmp_path):
    doc = json.loads(sw_ident.PINS.read_text(encoding="utf-8"))
    names, broker = sw_ident.pinned(), doc["upstream"]["kuksa-databroker"]
    assert names[broker["arm64_manifest"]] == "kuksa-databroker " + broker["version"]
    assert names[doc["connector"]["arm64"]["id"]] == "connector"
    hold = doc["cppbuild"]["binaries"]["arm64"]["sdv-hold"]
    assert names["sha256:" + hold["sha256"]] == "sdv-hold, sources " + hold["sources_sha256"][:16]
    assert sw_ident.pinned(tmp_path / "none") == {}


@pytest.fixture
def host(boards, tmp_path, monkeypatch):
    """The Pi 4's QNX host: the loader's own script answers what runs and whether the set is whole."""
    img, card = tmp_path / "boot", tmp_path / "card"
    img.mkdir()
    run = tmp_path / "set.run"
    text = (REPO / "sdv" / "cluster" / "host" / "sdv-set.sh").read_text(encoding="utf-8")
    for a, b in (("CARD=/sdv/cluster", card), ("IMG=/proc/boot", img), ("RUN=/tmp/sdv-set.run", run)):
        assert text.count(a + "\n") == 1
        text = text.replace(a + "\n", "%s=%s\n" % (a.split("=")[0], b))
    sh(img / "sdv-set.sh", text)
    sh(img / "pidin", "#!/bin/sh\n[ -e \"$0.none\" ] || echo '1 /x/qnx-cluster --renderer v2'\n")
    for name in ("qnx-cluster", "cl-super"):
        sh(img / name, "#!/bin/sh\n# " + name)
    files = {"qnx-cluster": b"#!/bin/sh\n", "args": b"--feed-peer 203.0.113.10\n"}
    sums = "".join("%s %s\n" % (hashlib.sha256(b).hexdigest(), n) for n, b in files.items())
    ident = hashlib.sha256(sums.encode("ascii")).hexdigest()[:16]
    (card / ident).mkdir(parents=True)
    for n, b in {**files, "SUMS": sums.encode("ascii")}.items():
        (card / ident / n).write_bytes(b)
        (card / ident / n).chmod(0o755)
    monkeypatch.setattr(sw_ident, "QNX_IMAGE", str(img))
    monkeypatch.setattr(sw_ident, "QNX_CARD", str(card))
    boards.config["boards"][3] = {"name": "Pi 4 host", "kind": "cluster", "reach": Boards.reach(img)}

    def read(capsys: Any, runs: Any) -> Any:
        run.write_text(runs + "\n", encoding="ascii")
        rc, got = boards.read(capsys, "--json")
        return rc, {k[1]: p for k, p in got.items() if k[0] == "Pi 4 host"}
    return read, ident, img, card


def test_the_qnx_hosts_cluster_set(host, capsys):
    read, ident, img, card = host
    rc, got = read(capsys, ident)
    assert rc == 0 and got["cluster set"]["version"] == "set " + ident and got["the host's image and its hypervisor"]["verdict"] == "not known"
    assert got["qnx-cluster"]["digest"] == "sha256:" + hashlib.sha256(b"#!/bin/sh\n").hexdigest()
    assert got["cl-super"]["digest"] == "sha256:" + hashlib.sha256((img / "cl-super").read_bytes()).hexdigest()
    rc, got = read(capsys, "image")
    assert rc == 0 and "image" in got["cluster set"]["note"]
    assert got["qnx-cluster"]["digest"] == "sha256:" + hashlib.sha256((img / "qnx-cluster").read_bytes()).hexdigest()
    (card / ident / "qnx-cluster").write_bytes(b"#!/bin/sh\n#\n")
    rc, got = read(capsys, ident)
    assert rc == 1 and got["cluster set"]["verdict"] == "differs"
    (img / "pidin.none").write_text("")
    rc, got = read(capsys, "image")
    assert rc == 1 and (got["cluster set"]["verdict"], got["cluster set"]["note"]) == ("not read", "no cluster runs")


def test_the_example_for_the_vehicle_is_taken():
    doc = json.loads((REPO / "sdv" / "ota" / "sw_ident.example.json").read_text(encoding="utf-8"))
    boards = sw_ident.check_config(doc)
    assert [(b["name"], b["kind"]) for b in boards] == [("Orin", "ota-lite"), ("Pi 4 guest", "ota-lite"), ("Pi 4 host", "cluster"), ("Pi 5", "pi5")]
    assert boards[0]["reach"] == [] and boards[0]["running"]


def test_another_pin_reads_nothing(boards, capsys):
    boards.pin = A
    assert boards.read(capsys) == (2, "")


def test_the_names_are_ota_lites():
    assert (sw_ident.APP_CONTAINER, sw_ident.IMAGE_LABEL) == (ota_lite.APP_CONTAINER, ota_lite.IMAGE_LABEL)
    assert '"%s"' % sw_ident.IMAGE_LABEL in sw_ident.OTA_LITE
