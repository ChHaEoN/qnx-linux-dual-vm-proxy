"""The Orin's own programs as one signed set (sdv/ota/PLATFORM.md): the list (platform_set.py) and the switch
(sdv/cpp/otapi5/platform_switch.cpp), with made-up programs, a made-up car, a docker that knows image IDs, and keys made here.

What this does not show: the vehicle's real programs changed under a real broker, a vehicle's interlock, or a board without power.
"""
from __future__ import annotations

import datetime
import hashlib
import importlib
import importlib.util
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

import pytest

REPO = Path(__file__).resolve().parents[1]
SRC = REPO / "sdv" / "cpp" / "otapi5" / "platform_switch.cpp"
IMG = ["sha256:" + c * 64 for c in "abc"]
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the list and the switch are made for Linux")


def _import(name: str) -> Any:
    d = str(REPO / "sdv" / "ota")
    sys.path.insert(0, d)
    try:
        return importlib.import_module(name)
    finally:
        sys.path.remove(d)


ps, rel, up = _import("platform_set"), _import("release"), _import("ota_update")


# --- the list ----------------------------------------------------------------------------------------------------------

def _tree(d: Path, version: str = "1", good: str = "0") -> Path:
    """A set: three programs that write what they did to the directory they are given, and the files the switch asks for."""
    for name, body in {
            "bin/start": 'echo "start $(cat "$1/version")" >> "$2/calls"\n[ -e "$2/hang-start" ] && { : > "$2/hanging"; sleep 60; }\n'
                         '[ -e "$2/running" ] && exit 1\ncp "$1/version" "$2/running"\n[ ! -e "$1/no-start" ]\n',
            "bin/stop": 'echo "stop $(cat "$1/version")" >> "$2/calls"\n[ -e "$2/hang-stop" ] && { : > "$2/hanging"; sleep 60; }\n'
                        'rm -f "$2/running"\n',
            "bin/check": 'echo "check $(cat "$1/version")" >> "$2/calls"\n[ -e "$2/hang-check" ] && { : > "$2/hanging"; sleep 60; }\n'
                         'cmp -s "$1/version" "$2/running" && exit "$(cat "$1/good")"\n'}.items():
        f = d / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("#!/bin/sh\n" + body, encoding="ascii")
        f.chmod(0o755)
    (d / "sdv" / "stack").mkdir(parents=True)
    (d / "sdv" / "stack" / "images.json").write_text(json.dumps({
        "upstream": {"kuksa-databroker": {"index_digest": IMG[0]}, "kuksa-can-provider": {"index_digest": IMG[1]}},
        "connector": {"arm64": {"id": IMG[2]}}}), encoding="ascii")
    (d / "gen.json").write_text("{}\n", encoding="ascii")
    (d / "version").write_text(version + "\n", encoding="ascii")
    (d / "good").write_text(good + "\n", encoding="ascii")
    return d


@linux
def test_a_list_names_every_file_and_image_and_a_change_is_seen(tmp_path, capsys):
    d = _tree(tmp_path / "s")
    assert ps.main(["build", str(d)]) == 0
    digest = capsys.readouterr().out.strip()
    lines = (d / "platform.lst").read_text(encoding="ascii").splitlines()
    assert lines[0] == ps.HEAD and lines[1:4] == ["image " + i for i in IMG]
    assert [ln.split(" ", 3)[3] for ln in lines[4:]] == ["bin/check", "bin/start", "bin/stop", "gen.json", "good", "sdv/stack/images.json", "version"]
    assert [ln.split(" ")[2] for ln in lines[4:]] == ["755"] * 3 + ["644"] * 4
    assert digest == "sha256:" + hashlib.sha256((d / "platform.lst").read_bytes()).hexdigest() == ps.check(d)
    (d / "more").write_text("x", encoding="ascii")
    with pytest.raises(ps.SetRefused, match="not as listed: more"):
        ps.check(d)
    (d / "more").unlink()
    (d / "version").write_text("2\n", encoding="ascii")
    with pytest.raises(ps.SetRefused, match="not as listed: version"):
        ps.check(d)


@linux
def test_a_link_an_odd_name_and_pins_without_the_broker_are_refused(tmp_path, capsys):
    d = _tree(tmp_path / "s")
    (d / "link").symlink_to("version")
    assert ps.main(["build", str(d)]) == 2 and "link is a link" in capsys.readouterr().err
    (d / "link").unlink()
    (d / "a b").write_text("x", encoding="ascii")
    assert ps.main(["build", str(d)]) == 2 and "cannot stand in a list" in capsys.readouterr().err
    (d / "a b").unlink()
    (d / "sdv/stack/images.json").write_text("{}", encoding="ascii")
    assert ps.main(["build", str(d)]) == 2 and "name no broker" in capsys.readouterr().err
    assert not (d / "platform.lst").exists()


def test_the_pins_of_this_tree_name_the_three_images():
    got = ps.pinned(json.loads((REPO / "sdv/stack/images.json").read_text(encoding="utf-8")))
    assert len(set(got)) == 3 and all(ps.IMAGE.fullmatch(i) for i in got)


def test_the_switch_and_the_updater_mean_the_same_words_and_times():
    lite, src = _import("ota_lite"), SRC.read_text(encoding="utf-8")

    def of(pattern: str) -> List[str]:
        m = re.search(pattern, src)
        assert m is not None, pattern
        return list(m.groups())
    assert ".".join(of(r"READS_MAJOR = (\d+), READS_MINOR = (\d+), READS_PATCH = (\d+)")) == lite.OTA_LITE_VERSION
    assert float(of(r"WORD_MAX_AGE_S = ([\d.]+)")[0]) == up.WORD_MAX_AGE_S
    assert float(of(r"VEHICLE_WAIT_S = ([\d.]+)")[0]) == up.VEHICLE_WAIT_S
    assert float(of(r"REQUEST_EVERY_S = (\d+)")[0]) == up.DRIVE_REQUEST_EVERY_S
    assert of(r' REQUEST = "([^"]+)"') == [up.DRIVE_REQUEST_FILE] and of(r'STAND_IN = "([^"]+)"') == [up.STAND_IN]
    assert of(r'UPDATER_LOCK = "([^"]+)", UPDATER_JOURNAL = "([^"]+)"') == [lite.RECONCILE_LOCK, lite.JOURNAL_FILE]
    assert of(r' LIST = "([^"]+)"') == [ps.LIST] and of(r'LIST_HEAD = "([^"]+)"') == [ps.HEAD] and of(r'APP = "([^"]+)"') == [ps.APP]


# --- the switch --------------------------------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def binary() -> Path:
    if not sys.platform.startswith("linux"):
        pytest.skip("the C++ binaries run in WSL Ubuntu-24.04 only")
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_platform", str(REPO / "sdv" / "cpp" / "build_image.py"))
    assert spec is not None and spec.loader is not None
    bi = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bi)
    f = bi.CACHE / "amd64" / "sdv-platform-switch" / bi.sources_sha256("sdv-platform-switch") / "sdv-platform-switch"
    if not f.is_file():
        (pytest.fail if os.environ.get("SDVCPP_REQUIRED") == "1" else pytest.skip)(
            "no %s: build it with `python3 sdv/cpp/build_image.py build --arch amd64 --extract`" % f)
    return Path(f)


class Car(threading.Thread):
    """The vehicle's side: ten times a second its word, held while the updater asks for it."""

    def __init__(self, w: "World") -> None:
        super().__init__(daemon=True)
        self.w, self.end = w, threading.Event()
        self.parked: Callable[[], bool] = lambda: True

    def run(self) -> None:
        f = self.w.d / "vehicle.json"
        while not self.end.wait(0.05):
            held = self.parked() and up.drive_requested(self.w.d, time.time())
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps({"time": time.time(), "mono": time.monotonic(), "boot": up.boot_id(), "parked": held,
                                       "drive_inhibited": held, "source": self.w.source}), encoding="ascii")
            os.replace(tmp, f)


class World:
    def __init__(self, d: Path, exe: Path) -> None:
        self.d, self.exe, self.source, self.root = d, exe, up.STAND_IN, d / "root"
        self.root.mkdir(mode=0o755)
        os.chmod(self.root, 0o755)
        for name in ("updater", "sets"):
            (d / name).mkdir()
        self.key = d / "key.pem"
        subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(self.key)], check=True, capture_output=True)
        self.key.chmod(0o600)
        self.pub = d / "key.pub"
        subprocess.run(["openssl", "pkey", "-in", str(self.key), "-pubout", "-out", str(self.pub)], check=True, capture_output=True)
        pin = rel.key_pin(str(self.pub))
        (d / "store").write_text("\n".join(IMG) + "\n", encoding="ascii")
        docker = d / "docker"
        docker.write_text('#!/bin/sh\ngrep -x -- "$5" "%s"\n' % (d / "store"), encoding="ascii")
        docker.chmod(0o755)
        (d / "l4t").write_text("# R39 (release), REVISION: 2.1, GCID: 1\n", encoding="ascii")
        (d / "time").write_text("network\n", encoding="ascii")
        (d / "armed").write_text("", encoding="ascii")
        self.conf: Dict[str, Any] = {
            "root": str(self.root), "kind": "test", "bench": True, "key_pub": str(self.pub), "key_pin": pin,
            "l4t_file": str(d / "l4t"), "time_state": str(d / "time"), "vehicle_file": str(d / "vehicle.json"), "request_dir": str(d),
            "armed_marker": str(d / "armed"), "measurement_marker": str(d / "measuring"), "updater_state": str(d / "updater"),
            "vss_generation": "gen.json", "docker": [str(docker)], "start": ["{set}/bin/start", "{set}", str(d)],
            "stop": ["{set}/bin/stop", "{set}", str(d)], "check": ["{set}/bin/check", "{set}", str(d)], "start_timeout_s": 30, "stop_timeout_s": 30,
            "check_timeout_s": 30, "check_rounds": 2, "check_every_s": 1, "check_within_s": 3}
        self.car = Car(self)
        self.car.start()

    def config(self) -> Path:
        f = self.d / "platform.json"
        f.write_text(json.dumps(self.conf), encoding="ascii")
        f.chmod(0o644)
        return f

    def set(self, version: str, sequence: int, good: str = "0", edit: Optional[Dict[str, Any]] = None,
            files: Optional[Dict[str, str]] = None) -> Path:
        """A signed set under sets/<version>."""
        d = _tree(self.d / "sets" / version, version, good)
        for name, body in (files or {}).items():
            (d / name).write_text(body, encoding="ascii")
        assert ps.main(["build", str(d)]) == 0
        later = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=1)
        st: Dict[str, Any] = {
            "statement": "sdv-ota-release/1", "test": True, "app": "platform", "version": "1.0.0", "image_id": ps.check(d),
            "manifest_digest": "sha256:" + "d" * 64, "arch": "arm64", "host_role": "orin",
            "compat": {"l4t": "R39.2.1", "vss_generation_digest": "sha256:" + hashlib.sha256(b"{}\n").hexdigest(), "ota_lite_min": "1.3.0"},
            "allowed_scenarios": ["none"], "sequence": sequence, "companions": [], "not_after": later.strftime("%Y-%m-%dT%H:%M:%SZ")}
        for k, v in (edit or {}).items():
            st[k] = dict(st[k], **v) if isinstance(v, dict) else v
        data = rel.canonical({k: v for k, v in st.items() if v is not None})
        (d / "statement.json").write_bytes(data)
        (d / "statement.sig").write_bytes(rel.sign_bytes(data, str(self.key), workdir=str(self.d)))
        return d

    def argv(self, word: str, given: Optional[Path] = None) -> List[str]:
        return [str(self.exe), word, "--config", str(self.config())] + (["--set", str(given)] if given else [])

    def run(self, word: str, given: Optional[Path] = None) -> "subprocess.CompletedProcess[str]":
        return subprocess.run(self.argv(word, given), capture_output=True, text=True, timeout=120)

    def calls(self) -> List[str]:
        """What the programs were asked to do, a check that was asked for several times once; read and emptied."""
        f = self.d / "calls"
        got = f.read_text(encoding="ascii").splitlines() if f.exists() else []
        f.unlink(missing_ok=True)
        return [c for i, c in enumerate(got) if i == 0 or c != got[i - 1]]

    def runs(self) -> Optional[str]:
        f = self.d / "running"
        return f.read_text(encoding="ascii").strip() if f.exists() else None

    def current(self) -> str:
        return (self.root / "current" / "version").read_text(encoding="ascii").strip()

    def open(self) -> bool:
        return (self.root / "state" / "journal.json").exists()


@pytest.fixture
def bare(binary, tmp_path) -> Iterator[World]:
    w = World(tmp_path, binary)
    yield w
    w.car.end.set()
    w.car.join()


@pytest.fixture
def w(bare) -> World:
    """Version 1 adopted and running."""
    done = bare.run("adopt", bare.set("1", 1))
    assert done.returncode == 0, done.stderr
    assert bare.calls() == [] and bare.current() == "1"
    (bare.d / "running").write_text("1\n", encoding="ascii")
    return bare


def test_a_signed_set_that_passes_its_check_stays(w):
    done = w.run("apply", w.set("2", 2))
    assert done.returncode == 0, done.stderr
    assert w.calls() == ["stop 1", "start 2", "check 2"]
    assert (w.runs(), w.current(), w.open()) == ("2", "2", False)
    assert not (w.d / up.DRIVE_REQUEST_FILE).exists()                    # the car is let go
    assert w.run("apply", w.set("3", 3)).returncode == 0                 # and the next one goes into the other slot
    assert (w.runs(), w.current()) == ("3", "3")
    done = w.run("status")
    assert done.returncode == 0 and "switch none" in done.stdout


def test_a_set_that_fails_its_check_goes_back_to_the_version_before(w):
    done = w.run("apply", w.set("2", 2, good="1"))
    assert done.returncode == 3, done.stderr
    assert w.calls() == ["stop 1", "start 2", "check 2", "stop 2", "start 1", "check 1"]
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)
    assert w.run("apply", w.set("2b", 2)).returncode == 0                # its sequence was not spent


def test_a_set_that_does_not_start_goes_back(w):
    assert w.run("apply", w.set("2", 2, files={"no-start": ""})).returncode == 3
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)


def test_a_statement_older_than_the_confirmed_one_is_refused(w):
    assert w.run("apply", w.set("3", 3)).returncode == 0
    w.calls()
    for version, sequence in (("2", 2), ("3b", 3)):                      # a lower number, and the same one for another set
        done = w.run("apply", w.set(version, sequence))
        assert done.returncode == 1 and "anti-rollback" in done.stderr
    assert w.calls() == [] and w.current() == "3"


def test_a_check_that_passes_once_and_then_fails_is_no_pass(w):
    f = w.d / "once"
    f.write_text('#!/bin/sh\n[ "$(cat "$1/version")" = 1 ] && exit 0\n[ -e "$2/seen" ] && exit 1\n: > "$2/seen"\n', encoding="ascii")
    f.chmod(0o755)
    w.conf["check"] = [str(f), "{set}", str(w.d)]
    assert w.run("apply", w.set("2", 2)).returncode == 3
    assert (w.runs(), w.current()) == ("1", "1")


@pytest.mark.parametrize("what,why,do", [
    ("no marker", "ota-armed", lambda w, st: (w.d / "armed").unlink()),
    ("a measurement", "measurement", lambda w, st: (w.d / "measuring").touch()),
    ("the car drives", "cannot be driven|is parked", lambda w, st: setattr(w.car, "parked", lambda: False)),
    ("a stand-in's word outside a bench", "not say bench", lambda w, st: w.conf.pop("bench")),
    ("no clock", "clock", lambda w, st: (w.d / "time").write_text("none\n")),
    ("the updater is at work", "updater", lambda w, st: (w.d / "updater" / "journal.json").touch()),
    ("another L4T", "L4T", lambda w, st: (w.d / "l4t").write_text("# R39 (release), REVISION: 9.9, x\n")),
    ("an image is missing", "not in the store", lambda w, st: (w.d / "store").write_text(IMG[0] + "\n")),
    ("a file changed", "bin/start is not the listed file", lambda w, st: (st / "bin/start").write_text("#!/bin/sh\n")),
    ("a file is a link", "version cannot be read", lambda w, st: ((st / "version").unlink(), (st / "version").symlink_to("good"))),
    ("another list", "not the one the statement names", lambda w, st: (st / "platform.lst").write_text(
        (st / "platform.lst").read_text().replace(" 755 ", " 644 ", 1))),
    ("another key", "pin", lambda w, st: w.conf.update(key_pin="sha256:" + "0" * 64)),
    ("a signature of something else", "signature", lambda w, st: (st / "statement.sig").write_bytes(b"\0" * 64)),
    ("the way back is broken", "good is not the listed file", lambda w, st: (w.root / "a" / "good").write_text("1\n")),
])
def test_what_is_refused_stops_nothing(w, what, why, do):
    st = w.set("2", 2)
    do(w, st)
    done = w.run("apply", st)
    assert done.returncode in (1, 2) and re.search(why, done.stderr), (what, done.stderr)
    assert w.calls() == [] and (w.runs(), w.current(), w.open()) == ("1", "1", False)


@pytest.mark.parametrize("edit,why", [
    ({"app": "hard-brake-hazard"}, "not for the platform"),
    ({"host_role": "pi4-linux", "compat": {"ota_lite_min": "1.3.0"}}, "another host|outside the format"),
    ({"companions": ["sha256:" + "7" * 64]}, "no payload"),
    ({"compat": {"ota_lite_min": "1.4.0"}}, "later updater"),
    ({"compat": {"vss_generation_digest": "sha256:" + "1" * 64}}, "signal generation"),
    ({"not_after": "2026-01-01T00:00:00Z"}, "not_after|expired|past"),
    ({"sequence": 1}, "sequence"),
    ({"test": None}, "outside the format"),
])
def test_a_statement_that_does_not_fit_is_refused(w, edit, why):
    done = w.run("apply", w.set("2", 2, edit=edit))
    assert done.returncode == 1 and re.search(why, done.stderr), done.stderr
    assert w.calls() == [] and w.current() == "1"


def _released(w: World, version: str, sequence: int) -> Path:
    """The set of World.set under a release statement."""
    d = w.set(version, sequence)
    st = json.loads((d / "statement.json").read_bytes())
    del st["test"]
    data = rel.canonical(dict(st, cloud_gate={"record": "r1", "run_id": "run"}))
    (d / "statement.json").write_bytes(data)
    (d / "statement.sig").write_bytes(rel.sign_bytes(data, str(w.key), workdir=str(w.d)))
    return d


def test_a_stand_ins_word_never_counts_under_a_release_statement(w):
    st = _released(w, "2", 1)
    w.conf["kind"] = "release"
    done = w.run("apply", st)
    assert done.returncode == 2 and "bench beside a release key" in done.stderr
    del w.conf["bench"]
    done = w.run("apply", st)
    assert done.returncode == 1 and "names no bench" in done.stderr
    assert w.calls() == [] and w.current() == "1"
    w.source = "interlock"
    assert w.run("apply", st).returncode == 0


APP = {"image_id": "sha256:" + "1" * 64, "name": "vehicle-view", "app_version": "1.0.0", "ref": "r"}


@pytest.mark.parametrize("more,rests", [
    ({}, True), ({"current": APP}, True), ({"current": APP, "unreadable": [APP["image_id"]]}, True), ({"state": "switching", "current": APP}, False),
    ({"current": APP, "status_pending": "applied"}, False), ({"current": APP, "waiting": APP["image_id"]}, False), ({"state": None}, False)])
def test_the_journal_that_the_updater_keeps_stops_a_switch_only_while_something_is_open(w, more, rests):
    """In ota-lite's own form (Updater._write_journal), which stays there after every switch and every repair."""
    lite = _import("ota_lite")

    class Kept:
        def _put(self, name: str, data: bytes) -> None:
            (w.d / "updater" / name).write_bytes(data)
    lite.Updater._write_journal(Kept(), more.get("state", "settled"), more.get("current"), None, pending=more.get("status_pending"),
                                unreadable=more.get("unreadable", ()), waiting=more.get("waiting"))
    done = w.run("apply", w.set("2", 2))
    assert done.returncode == (0 if rests else 1), done.stderr
    assert w.current() == ("2" if rests else "1") and (rests or (w.calls() == [] and "refused at updater" in done.stderr))


def test_the_directories_of_a_slot_do_not_take_the_callers_mask(w):
    old = os.umask(0)
    try:
        assert w.run("apply", w.set("2", 2)).returncode == 0
    finally:
        os.umask(old)
    assert [p for p in w.root.rglob("*") if not p.is_symlink() and p.stat().st_mode & 0o022] == []


def test_a_start_that_outlives_the_killed_switch_is_waited_for(w):
    """As sdv/vehicle does: one start or stop at a time, any other is refused; the start's child goes on when the switch is killed."""
    for name, body in {
            "start": 'echo "start $(cat "$1/version")" >> "$2/calls"\n'
                     'flock -n "$2/one" sh -c \'sleep 4; cp "$0/version" "$1/running"\' "$1" "$2" &\nwait $!\n',
            "stop": 'echo "stop $(cat "$1/version")" >> "$2/calls"\nflock -n "$2/one" rm -f "$2/running"\n'}.items():
        f = w.d / ("one-" + name)
        f.write_text("#!/bin/sh\n" + body, encoding="ascii")
        f.chmod(0o755)
        w.conf[name] = [str(f), "{set}", str(w.d)]
    w.conf["check_within_s"] = 6
    p = subprocess.Popen(w.argv("apply", w.set("2", 2)), stderr=subprocess.DEVNULL)
    end = time.monotonic() + 60
    while not (w.d / "calls").exists() or "start 2" not in (w.d / "calls").read_text(encoding="ascii"):
        assert time.monotonic() < end and p.poll() is None
        time.sleep(0.05)
    time.sleep(0.5)
    p.send_signal(signal.SIGKILL)
    p.wait()
    done = w.run("recover")
    assert done.returncode == 0, done.stderr
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)


def test_the_document_does_not_let_enable_write_the_boots_start():
    """vehicle.py enable resolves its own path, so its unit names a slot: the document has to say so for as long as it does."""
    assert "vehicle_boot.unit_text(sys.executable, str(Path(__file__).resolve())" in (REPO / "sdv/vehicle/vehicle.py").read_text(encoding="utf-8")
    text = " ".join((REPO / "sdv/ota/PLATFORM.md").read_text(encoding="utf-8").split())
    assert "`vehicle.py enable` as it is writes the slot behind the link" in text


def test_a_test_statement_does_not_count_under_a_releases_key(w):
    st = w.set("2", 2)
    del w.conf["bench"]
    w.conf["kind"] = "release"
    done = w.run("apply", st)
    assert done.returncode == 1 and "a test statement, and the configuration's key is for a release" in done.stderr


def test_a_car_let_go_right_after_the_stop_gets_the_version_before(w):
    """The word ends with the old programs: so does sdv-hold's, which reads the engagement from the broker."""
    w.car.parked = lambda: w.runs() is not None
    stop = w.d / "slow"
    stop.write_text('#!/bin/sh\n"$1/bin/stop" "$1" "$2"; sleep 2\n', encoding="ascii")
    stop.chmod(0o755)
    w.conf["stop"] = [str(stop), "{set}", str(w.d)]
    done = w.run("apply", w.set("2", 2))
    assert done.returncode == 3, done.stderr
    assert "start 2" not in w.calls() and (w.runs(), w.current()) == ("1", "1")


def _cut(w: World, at: str) -> None:
    """`apply` of version 2, killed while the program `at` runs."""
    (w.d / ("hang-" + at)).touch()
    p = subprocess.Popen(w.argv("apply", w.set("2", 2)), stderr=subprocess.DEVNULL)
    end = time.monotonic() + 60
    while not (w.d / "hanging").exists():
        assert time.monotonic() < end and p.poll() is None
        time.sleep(0.02)
    p.send_signal(signal.SIGKILL)
    p.wait()
    for f in ("hang-" + at, "hanging"):
        (w.d / f).unlink()
    w.calls()


@pytest.mark.parametrize("at", ["stop", "start", "check"])
def test_a_switch_that_is_killed_is_undone_and_never_repeated(w, at):
    _cut(w, at)
    assert w.open() and w.current() == "1"
    done = w.run("apply", w.set("3", 3))
    assert done.returncode == 1 and "recover" in done.stderr
    done = w.run("recover")
    assert done.returncode == 0, done.stderr
    assert w.calls() == ["stop 1" if at == "stop" else "stop 2", "start 1", "check 1"]
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)
    assert w.run("recover").returncode == 0 and w.calls() == []          # a second time there is nothing to do


@pytest.mark.parametrize("at", ["stop", "start", "check"])
def test_after_a_loss_of_power_the_board_starts_the_version_before(w, at):
    _cut(w, at)
    (w.d / "running").unlink(missing_ok=True)                            # nothing runs after a start
    j = w.root / "state" / "journal.json"
    j.write_text(json.dumps(dict(json.loads(j.read_text()), boot="another start")))
    assert w.current() == "1"                                            # what the board's start takes, before any repair
    assert w.run("recover").returncode == 0 and w.calls() == []          # nothing started here: a car may drive by now
    assert not w.open() and w.current() == "1"
    assert w.run("status").returncode == 0


def test_a_cut_on_either_side_of_the_confirmation(w):
    """The states between the last check and the end, laid by hand: accepted is written, then the link, then the journal goes."""
    st = w.set("2", 2)
    assert w.run("apply", st).returncode == 0
    j = {"version": 1, "phase": "starting", "from": "a", "to": "b", "boot": up.boot_id(), "sequence": 2, "statement": "0" * 64}
    (w.root / "state" / "journal.json").write_text(json.dumps(j))
    w.calls()
    assert w.run("recover").returncode == 0                              # the link was written: version 2 is confirmed
    assert w.calls() == [] and (w.runs(), w.current(), w.open()) == ("2", "2", False)
    (w.root / "current").unlink()
    (w.root / "current").symlink_to("a")
    (w.root / "state" / "journal.json").write_text(json.dumps(j))
    assert w.run("recover").returncode == 0                              # it was not: back to version 1
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)
    assert w.run("apply", st).returncode == 0                            # and the same statement may come again
    assert w.current() == "2"


def test_a_version_before_that_does_not_come_back_keeps_the_journal(w):
    st = w.set("2", 2, good="1")
    w.conf["check"] = ["/bin/false"]
    done = w.run("apply", st)
    assert done.returncode == 4 and w.open() and w.runs() == "1"         # it is left as it stands, started
    w.conf["check"] = ["{set}/bin/check", "{set}", str(w.d)]
    assert w.run("recover").returncode == 0
    assert (w.runs(), w.current(), w.open()) == ("1", "1", False)


def test_without_a_configuration_nothing_is_done(bare):
    st = bare.set("1", 1)
    for conf, why in ((bare.d / "none.json", "not set up"), (bare.config(), "nobody else")):
        if conf.exists():
            conf.chmod(0o666)
        done = subprocess.run([str(bare.exe), "adopt", "--config", str(conf), "--set", str(st)], capture_output=True, text=True, timeout=60)
        assert done.returncode == 2 and why in done.stderr
    bare.conf["more"] = 1
    assert "unknown member" in bare.run("adopt", st).stderr
    del bare.conf["more"]
    done = bare.run("apply", st)
    assert done.returncode == 1 and "adopted" in done.stderr             # and no first set comes in by an update
    assert list(bare.root.glob("[abc]*")) == []


def test_a_first_set_is_adopted_once(w):
    done = w.run("adopt", w.set("2", 2))
    assert done.returncode == 1 and "already" in done.stderr
    assert w.current() == "1"


# --- the glue and the document -----------------------------------------------------------------------------------------

@linux
def test_the_sets_own_programs_are_run_in_order_with_the_owners_words(tmp_path):
    d, args, calls = tmp_path / "set", tmp_path / "args", tmp_path / "calls"
    args.mkdir()
    for rel_path in ("sdv/vehicle/vehicle.py", "sdv/ota/ota_lite.py"):
        f = d / rel_path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("import os, sys\nname = os.path.basename(__file__)\nopen(%r, 'a').write(' '.join([name] + sys.argv[1:]) + '\\n')\n"
                     "sys.exit(int(os.environ.get(name[:3] + '_RC', '0')))\n" % str(calls), encoding="ascii")

    def run(word: str, **env: str) -> Any:
        calls.unlink(missing_ok=True)
        done = subprocess.run(["/bin/sh", str(REPO / "sdv/ota/platform-run.sh"), word, str(d), str(args)], capture_output=True, timeout=60,
                              env=dict(os.environ, **env))
        return done.returncode, calls.read_text(encoding="ascii").splitlines() if calls.exists() else []
    assert run("start") == (2, [])
    (args / "vehicle").write_text("--board-free\n--config\n/a b\n", encoding="ascii")
    (args / "updater").write_text("--vss-gen\n{set}/gen.json", encoding="ascii")
    up_, unit = "vehicle.py up --board-free --config /a b", "ota_lite.py unit start --vss-gen %s/gen.json" % d
    assert run("start") == (0, [up_, unit])
    assert run("start", veh_RC="3") == (0, [up_, unit])                  # up, but a part shows nothing yet: the check decides
    assert run("start", veh_RC="1") == (1, [up_])
    assert run("stop") == (0, ["ota_lite.py unit stop", "vehicle.py down"])
    assert run("stop", ota_RC="1") == (1, ["ota_lite.py unit stop"])
    assert run("check") == (0, ["vehicle.py status", "ota_lite.py unit status"])
    assert run("check", veh_RC="1")[0] == run("check", ota_RC="1")[0] == 1


def test_the_configuration_of_the_document_is_the_one_the_switch_reads():
    text = (REPO / "sdv/ota/PLATFORM.md").read_text(encoding="utf-8")
    block = re.search(r"```json\n(.*?)```", text, re.S)
    assert block is not None
    conf = json.loads(block.group(1))
    src = SRC.read_text(encoding="utf-8")
    read = re.findall(r'c\.\w+ = (?:text_of|path_of|words|number)\("(\w+)"', src)
    assert len(read) == len(set(read)) and set(conf) == set(read)
    for word in ("start", "stop", "check"):
        assert conf[word][2] == word and (REPO / conf[word][1].replace("{set}/", "")).is_file()
