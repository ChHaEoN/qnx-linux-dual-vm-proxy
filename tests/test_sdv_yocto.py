"""sdv/yocto read without a build: pins, the files the recipes name, the seeded updater, and no secret, address or figure in the folder."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Dict, List, Tuple

import pytest

REPO = Path(__file__).resolve().parent.parent
Y = REPO / "sdv" / "yocto"
LAYER = Y / "meta-sdv"
FILES = sorted(p for p in Y.rglob("*") if p.is_file() and "__pycache__" not in p.parts)
RECIPES = [p for p in FILES if p.suffix in (".bb", ".bbappend")]
UNITS = [p for p in FILES if p.suffix == ".service"]
SHELL = [p for p in FILES if p.read_bytes().startswith(b"#!/bin/sh")]
SH = shutil.which("sh")
needs_sh = pytest.mark.skipif(SH is None or os.name == "nt", reason="needs a POSIX sh and its file modes")


def name(p: Path) -> str:
    return p.relative_to(Y).as_posix()


def variables(text: str) -> Dict[str, str]:
    """NAME (with its overrides) -> value, of the quoted one-value assignments; a later one of the same name is added on."""
    out: Dict[str, str] = {}
    joined = text.replace("\\\n", " ")
    for m in re.finditer(r'^([A-Za-z][\w:.${}+\[\]-]*?)\s*(?:\?\?=|\?=|:=|\+=|=\+|\.=|=)\s*"((?:[^"\\]|\\.)*)"', joined, re.M):
        out[m.group(1)] = (out.get(m.group(1), "") + " " + m.group(2)).strip()
    return out


def seed_files() -> List[List[str]]:
    v = variables((LAYER / "recipes-sdv/sdv-ota/sdv-ota_1.0.bb").read_text(encoding="utf-8"))
    return [x.split(":") for x in v["SEED_FILES"].split()]


def push() -> ModuleType:
    spec = importlib.util.spec_from_file_location("yocto_guest_push", REPO / "sdv/ota/guest/guest_push.py")
    assert spec is not None and spec.loader is not None
    m = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = m
    spec.loader.exec_module(m)
    return m


# --- the pins ----------------------------------------------------------------------------------------------------------------

def test_every_layer_is_pinned_to_a_commit_and_used() -> None:
    rows = [x.split() for x in (Y / "layers.txt").read_text(encoding="utf-8").splitlines() if x and not x.startswith("#")]
    assert [r[0] for r in rows] == ["bitbake", "openembedded-core", "meta-yocto", "meta-openembedded", "meta-virtualization"]
    build = (Y / "build.sh").read_text(encoding="utf-8")
    for d, url, commit in rows:
        assert url.startswith("https://") and re.fullmatch(r"[0-9a-f]{40}", commit), d
        assert d in build
    assert not re.search(r"AUTOREV", "".join(p.read_text(encoding="utf-8") for p in FILES))


@pytest.mark.parametrize("recipe", RECIPES, ids=name)
def test_a_remote_source_has_a_pin_and_a_local_one_exists(recipe: Path) -> None:
    text = recipe.read_text(encoding="utf-8")
    v = variables(text)
    uris = " ".join(val for k, val in v.items() if k.split(":")[0] == "SRC_URI").replace("${@", "")
    folders = [recipe.parent / "files", recipe.parent / recipe.name.split("_")[0], REPO]
    for uri in re.findall(r"\b(?:file|git|https?)://[^\s\"']+", uris):
        if uri.startswith("file://"):
            assert any((d / uri[7:]).is_file() for d in folders), uri
        else:
            assert uri.startswith("git://") and "protocol=https" in uri, uri
            tag = re.search(r"name=(\w+)", uri)
            assert tag and re.fullmatch(r"[0-9a-f]{40}", v["SRCREV_" + tag.group(1)])
    if "inherit pypi" in text:
        assert re.fullmatch(r"[0-9a-f]{64}", v["SRC_URI[sha256sum]"])
    if recipe.suffix == ".bb":
        assert v.get("LICENSE") and v.get("SUMMARY")


def test_the_reader_of_recipes_reads_what_it_should() -> None:
    v = variables('A = "x \\\n    y"\nA:append = " z"\nB[sha256sum] = "1"\nB += "2"\nB += "3"\n# C = "no"\n')
    assert v["A"].split() == ["x", "y"] and v["A:append"] == "z" and v["B[sha256sum]"] == "1" and v["B"] == "2 3" and "C" not in v


# --- our programs ---------------------------------------------------------------------------------------------------------------

def test_the_seeded_files_are_the_ones_the_push_installs() -> None:
    gp = push()
    assert sorted((s, d) for s, d, _ in seed_files()) == sorted(gp.INSTALL_FILES)
    assert {d for _, d, mode in seed_files() if mode == "0755"} == set(gp.EXECUTABLE)
    assert {mode for _, _, mode in seed_files()} == {"0644", "0755"}


@needs_sh
def test_the_seed_fills_an_empty_disk_and_leaves_an_updater_alone(tmp_path: Path) -> None:
    seed, data = tmp_path / "seed", tmp_path / "data"
    for src, dst, mode in seed_files():
        p = seed / dst
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / src, p)
        p.chmod(int(mode, 8))
    script = [str(SH), str(LAYER / "recipes-sdv/sdv-ota/files/sdv-seed"), str(seed), str(data)]

    def tree(root: Path) -> Dict[str, bytes]:
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

    subprocess.run(script, check=True, capture_output=True)
    assert tree(data) == tree(seed)
    assert os.access(data / "ota/run", os.X_OK) and not os.access(data / "tmpfiles.conf", os.X_OK)
    (data / "tmpfiles.conf").write_text("pushed later")
    subprocess.run(script, check=True, capture_output=True)
    assert (data / "tmpfiles.conf").read_text() == "pushed later"
    # a cut before the last file: everything is written again
    (data / "ota/run").unlink()
    subprocess.run(script, check=True, capture_output=True)
    assert tree(data) == tree(seed)


@needs_sh
def test_the_seed_writes_the_file_the_units_look_for_last(tmp_path: Path) -> None:
    seed, data, stub = tmp_path / "seed", tmp_path / "data", tmp_path / "bin"
    for f in ("ota/run", "zz/last", "aa/first"):
        (seed / f).parent.mkdir(parents=True, exist_ok=True)
        (seed / f).write_text(f)
    stub.mkdir()
    # a power cut at the first sync, which comes before ota/run
    (stub / "sync").write_text("#!/bin/sh\nkill -9 $PPID\n")
    (stub / "sync").chmod(0o755)
    script = [str(SH), str(LAYER / "recipes-sdv/sdv-ota/files/sdv-seed"), str(seed), str(data)]
    subprocess.run(script, env={"PATH": "%s:/usr/bin:/bin" % stub}, capture_output=True, check=False)
    assert (data / "zz/last").is_file() and (data / "aa/first").is_file() and not (data / "ota/run").exists()


@needs_sh
@pytest.mark.parametrize("saved, now, moved", [
    ("2026-01-02 03:04:05", 0, "@1767323045"), ("2026-01-02 03:04:05", 1767323045, ""), ("", 0, ""), (None, 0, "")])
def test_the_saved_clock_only_moves_the_clock_forward(tmp_path: Path, saved: "str | None", now: int, moved: str) -> None:
    file, stub, log = tmp_path / "clock", tmp_path / "bin", tmp_path / "set"
    if saved is not None:
        file.write_text(saved + "\n" if saved else "")
    stub.mkdir()
    real = shutil.which("date")
    (stub / "date").write_text(
        "#!/bin/sh\ncase \"$*\" in\n'-u +%%s') echo %d ;;\n'-u -s '*) echo \"$3\" >%s ;;\n*) exec %s \"$@\" ;;\nesac\n" % (now, log, real))
    (stub / "date").chmod(0o755)
    tool = [str(SH), str(LAYER / "recipes-sdv/sdv-timesync/files/fake-hwclock")]
    env = {"PATH": "%s:/usr/bin:/bin" % stub, "FILE": str(file)}
    subprocess.run(tool + ["load"], env=env, check=True)
    assert (log.read_text().strip() if log.exists() else "") == moved
    subprocess.run(tool + ["save"], env={"PATH": "/usr/bin:/bin", "FILE": str(file)}, check=True)
    assert re.fullmatch(r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\n", file.read_text())
    assert subprocess.run(tool, env=env, capture_output=True, check=False).returncode == 2


def test_the_time_client_is_timesyncs_own() -> None:
    append = (LAYER / "recipes-support/chrony/chrony_%.bbappend").read_text(encoding="utf-8")
    assert "install -m 0644 ${UNPACKDIR}/sdv/timesync/guest/chrony.conf.in ${D}${sysconfdir}/chrony.conf" in append
    gate = (REPO / "sdv/timesync/guest/sdv-time-gate.service").read_text(encoding="utf-8")
    recipe = (LAYER / "recipes-sdv/sdv-timesync/sdv-timesync_1.0.bb").read_text(encoding="utf-8")
    path = re.search(r"^ExecStart=(\S+)", gate, re.M)
    assert path and "${D}%s\n" % path.group(1) in recipe
    assert "sdv/timesync/orin/sdv-time-late.service ${D}${systemd_system_unitdir}/sdv-time-late.service\n" in recipe
    assert "sdv-time-late.service" in "".join(re.findall(r"^SYSTEMD_SERVICE.*$", recipe, re.M))          # enabled in the image
    assert "chrony.service" in gate and "ln -s chronyd.service ${D}${systemd_system_unitdir}/chrony.service" in recipe
    assert (LAYER / "recipes-sdv/sdv-timesync/files/sdv-time-gate.default").read_text() == "SDV_TIME_GATE_ARGS=--follower\n"


# --- the guest ---------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("unit", UNITS, ids=name)
def test_a_unit_waits_for_the_data_disk_and_its_program_is_installed(unit: Path) -> None:
    text = unit.read_text(encoding="utf-8")
    assert "RequiresMountsFor=/data" in text and "WantedBy=multi-user.target" in text
    recipe = next(unit.parent.parent.glob("*.bb")).read_text(encoding="utf-8")
    assert unit.name in variables(recipe)["SYSTEMD_SERVICE:${PN}"]
    program = re.search(r"^ExecStart=-?(\S+)", text, re.M)
    assert program
    if program.group(1).startswith("/data/"):
        assert "ConditionPathExists=" + program.group(1) in text
    else:
        assert (unit.parent / Path(program.group(1)).name).is_file()


def test_everything_that_writes_writes_on_the_data_disk() -> None:
    files = LAYER / "recipes-sdv/sdv-guest/files"
    docker = json.loads((files / "daemon.json").read_text(encoding="utf-8"))
    assert docker["data-root"] == "/data/docker" and docker["bridge"] == "none" and docker["iptables"] is False
    assert 'root = "/data/containerd"' in (files / "containerd.toml").read_text(encoding="utf-8")
    fstab = [x.split() for x in (LAYER / "recipes-core/base-files/files/fstab").read_text(encoding="utf-8").splitlines() if x and x[0] != "#"]
    assert [(x[0], x[1], x[2]) for x in fstab] == [("tmpfs", "/var", "tmpfs"), ("tmpfs", "/tmp", "tmpfs"), ("LABEL=sdvdata", "/data", "ext4")]
    assert "nofail" in fstab[2][3]
    image = (LAYER / "recipes-core/images/sdv-guest-image.bb").read_text(encoding="utf-8")
    assert 'IMAGE_FEATURES += "read-only-rootfs"' in image
    for feature in ("empty-root-password", "allow-empty-password", "allow-root-login", "serial-autologin-root", "debug-tweaks"):
        assert not any(feature in p.read_text(encoding="utf-8") for p in FILES)


def test_ssh_takes_keys_only() -> None:
    conf = (LAYER / "recipes-sdv/sdv-guest/files/sshd.conf").read_text(encoding="utf-8").splitlines()
    for line in ("PasswordAuthentication no", "KbdInteractiveAuthentication no", "AuthenticationMethods publickey",
                 "AuthorizedKeysFile /data/ssh/authorized_keys"):
        assert line in conf


def test_the_kernel_fragment_is_well_formed_and_built_in() -> None:
    text = (LAYER / "recipes-kernel/linux/linux-yocto/sdv-guest.cfg").read_text(encoding="utf-8")
    lines = [x for x in text.splitlines() if re.match(r"(# )?CONFIG_", x)]
    names = [x.lstrip("# ").split("=")[0].split()[0] for x in lines]
    assert len(names) == len(set(names))
    assert all(re.fullmatch(r'CONFIG_\w+=(y|"[^"]*")|# CONFIG_\w+ is not set', x) for x in lines)
    for need in ("VIRTIO_MMIO", "VIRTIO_BLK", "VIRTIO_NET", "VIRTIO_CONSOLE", "SQUASHFS_XZ", "EXT4_FS", "OVERLAY_FS", "IP_PNP", "IKCONFIG_PROC"):
        assert "CONFIG_%s=y" % need in lines


def boot_test() -> ModuleType:
    spec = importlib.util.spec_from_file_location("yocto_boot_test", Y / "boot_test.py")
    assert spec is not None and spec.loader is not None
    bt = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = bt
    spec.loader.exec_module(bt)
    return bt


def test_the_boot_test_uses_the_boards_order_and_checks_the_whole_fragment() -> None:
    bt = boot_test()
    g = bt.Guest(Path("Image"), Path("root"), Path("data"), Path("work"))
    argv = g.argv("linux", False)
    for a in (argv, g.argv("linux", True), g.argv("darwin", False)):
        assert a.index("virtio-blk-device,drive=root") < a.index("virtio-blk-device,drive=data")
    assert "virt,gic-version=2" in argv and "cortex-a72" in argv
    assert "kvm" in g.argv("linux", True) and "hvf" in g.argv("darwin", False)
    line = argv[argv.index("-append") + 1]
    assert "root=/dev/vdb ro rootfstype=squashfs" in line and "console=hvc0" in line
    frag = (LAYER / "recipes-kernel/linux/linux-yocto/sdv-guest.cfg").read_text(encoding="utf-8")
    assert bt.fragment_missing(frag) == []
    other = frag.replace("CONFIG_VETH=y", "CONFIG_VETH=m") + "CONFIG_VSOCKETS=m\n"
    assert bt.fragment_missing(other) == ["CONFIG_VETH=y", "# CONFIG_VSOCKETS is not set"]


def test_the_boot_test_waits_longer_for_the_app_than_the_time_gate_may_take(monkeypatch: pytest.MonkeyPatch) -> None:
    bt = boot_test()
    unit = (REPO / "sdv/timesync/guest/sdv-time-gate.service").read_text(encoding="utf-8")
    assert "\nTimeoutStartSec=%d\n" % bt.GATE_S in unit
    g = bt.Guest(Path("Image"), Path("root"), Path("data"), Path("work"))
    slept: List[float] = []
    asked: List[Tuple[str, float]] = []

    def sh(command: str, timeout: float = 300) -> Tuple[int, str]:
        asked.append((command, timeout))
        return 0, ""
    monkeypatch.setattr(bt.time, "sleep", slept.append)
    monkeypatch.setattr(g, "sh", sh)
    assert not g.wait("sha256:0", "1.0.0") and sum(slept) == bt.APP_S
    assert "sdv-time-gate" in asked[0][0] and "seq %d" % bt.GATE_S in asked[0][0] and asked[0][1] > bt.GATE_S


def test_a_check_that_did_not_run_is_no_pass(capsys: pytest.CaptureFixture[str]) -> None:
    bt = boot_test()
    c = bt.Checks()
    assert c("a", True) and c.end() == 0
    c.not_run("disk", "no tool")
    assert c.end() == 3
    c("b", False, "why")
    assert c.end() == 1
    assert capsys.readouterr().out.splitlines() == [
        "PASS a", "BOOT TEST PASS", "NOT RUN disk no tool", "BOOT TEST INCOMPLETE, not run: disk", "FAIL b why", "BOOT TEST FAIL 1"]


def test_the_kernel_is_in_the_lists() -> None:
    text = (Y / "build.sh").read_text(encoding="utf-8")
    for out in ("packages.txt", "licences.txt"):
        assert re.search(r"linux-yocto.*>>\"\$O/%s\"" % re.escape(out), text)
    assert "sbom-kernel.spdx.json" in text and "--untracked-files=no" not in text


# --- no secret, address or figure ---------------------------------------------------------------------------------------------------

ADDRESS = re.compile(r"(?<![\w.])(\d{1,3}(?:\.\d{1,3}){3})(?![\w.])")
SECRET = re.compile(r"-----BEGIN [A-Z ]*KEY-----\n|\bssh-(?:ed25519|rsa) AAAA|\$[156y]\$|\bAKIA[0-9A-Z]{12}|(?:EXTRA_USERS_PARAMS|usermod -p)")
MAC = re.compile(r"(?i)\b[0-9a-f]{2}(?::[0-9a-f]{2}){5}\b")
FIGURE = re.compile(r"(?i)\b\d+(?:\.\d+)?\s*(?:ms|us|µs|fps|msg/s|MiB/s|MB/s)\b")


def allowed(address: str) -> bool:
    return address.startswith(("127.0.", "203.0.113.", "255.255.255."))


@pytest.mark.parametrize("path", FILES, ids=name)
def test_no_secret_address_or_figure(path: Path) -> None:
    raw = path.read_bytes()
    assert b"\r" not in raw
    text = raw.decode("utf-8")
    assert not SECRET.search(text) and not MAC.search(text) and not FIGURE.search(text)
    assert [a for a in ADDRESS.findall(text) if not allowed(a)] == []
    if LAYER in path.parents:
        assert ADDRESS.findall(text) == []


def test_the_patterns_find_what_they_look_for() -> None:
    assert ADDRESS.findall("at 192.0.2.7, not 1.2.3.4.5") == ["192.0.2.7"] and not allowed("192.0.2.7")
    assert SECRET.search("-----BEGIN OPENSSH PRIVATE" + " KEY-----\n") and SECRET.search("root:$6$" + "x")
    assert MAC.search("02:00:00:00:00:0" + "1") and FIGURE.search("took 12 ms") and not FIGURE.search("5 processors")


@pytest.mark.skipif(shutil.which("bash") is None or os.name == "nt", reason="needs bash")
def test_the_scripts_parse() -> None:
    subprocess.run(["bash", "-n", str(Y / "build.sh")], check=True)
    assert {p.name for p in SHELL} == {"sdv-seed", "fake-hwclock", "sdv-hostkey", "sdv-ready"}
    for p in SHELL:
        subprocess.run(["sh", "-n", str(p)], check=True)
