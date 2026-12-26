"""test_sdv_drill_overspeed.py -- the overspeed app through the drill (sdv/drill/overspeed.py), on test_sdv_drill.py's stand-ins.

Nothing starts a container or reaches a registry, a databroker or the network. What it holds:
  * `manifest`: the hazard app 1.0.0 and the three versions of the app, taken by the updater's own check; its refusals;
  * `run`: the five steps, each switch asked only while the car is parked, the recording played through after steps 2 to 4,
    the limit in the databroker and in the app's log, the warning on and off; each way a check fails; what is refused
    before anything starts, a stack without the app's signals first;
  * `build`: the argv, the context and the 1.2.0 made from 1.1.0, on a store of its own;
  * `gate`: a PASS for the pinned good versions only and from the cloud gate's host role only, never from the hazard app's
    run, and the hazard gate never from this one; the pins held to images.json's binary.

Every digest here is a documentation value. Does not demonstrate: anything on a real stack, updater or Docker.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import pytest

import test_sdv_drill as td
from test_sdv_drill import Done, bd, dr, ota, rel, spool  # noqa: F401  (fixtures)

OVER = "overspeed-warning"
HAZ = td.APP
TABLE = [(1, HAZ, "1.0.0", "applied", False), (2, OVER, "1.0.0", "applied", False), (3, OVER, "1.1.0", "applied", False),
         (4, OVER, "1.1.0", "rolled-back", True), (5, HAZ, "1.0.0", "applied", False)]


@pytest.fixture()
def ov(dr: Any) -> Any:                                                                                      # noqa: F811
    return td._import(td.DRILL_DIR, "overspeed")


def app_set(arch: str = "arm64") -> Dict[str, td.Img]:
    base = [("%s overspeed base " % arch).encode() * 8]
    top = {v: base + [("%s config %s" % (arch, v)).encode()] for v in ("1.0.0", "1.1.0")}
    exe = ["/app/bin/sdv-overspeed-warning"]
    return {"1.0.0": td.synth(arch, top["1.0.0"], "1.0.0", exe), "1.1.0": td.synth(arch, top["1.1.0"], "1.1.0", exe),
            "1.2.0": td.synth(arch, top["1.1.0"], "1.1.0", ["python", "-c", "raise SystemExit(3)"])}


def write_app_images(path: Path, arch: str = "arm64", **change: Any) -> Path:
    doc = {"format": 1, "app": OVER, "arch": arch, "images": {v: {"id": i.id, "config_digest": i.config_digest, "tag": "t"}
                                                              for v, i in app_set(arch).items()}}
    doc.update(change)
    path.write_text(json.dumps(doc), encoding="utf-8")
    return path


def staged(tmp_path: Path, host_role: str, signals: bool = True) -> Path:
    """The stack run with a recording that opens at a standstill, and the app's signals staged beside it."""
    sr = td.stack_run(tmp_path, host_role)
    frames = ["(%f) vcan0 0C8#%s" % (i * 0.02, "0000000000000000" if i < 50 else "0102030405060708") for i in range(100)]
    (sr / "in" / "sigsim.log").write_text("\n".join(frames) + "\n", encoding="ascii")
    if signals:
        (sr / "in" / "app-overspeed-warning.vss.json").write_text("{}", encoding="utf-8")
    return sr


def make_manifest(ov: Any, tmp_path: Path, arch: str = "arm64", transport: str = "local-build", signals: bool = True,
                  role: Optional[str] = None) -> Tuple[Path, Path]:
    role = role or ("a1-metal" if arch == "arm64" else "pc")
    sr = staged(tmp_path, role, signals)
    out = tmp_path / "manifest.json"
    argv = ["manifest", "--host-role", role, "--arch", arch, "--transport", transport, "--stack-run", str(sr), "--out", str(out),
            "--app-images", str(write_app_images(tmp_path / "app-images.json", arch))]
    argv += ["--pins", str(td.write_pins(tmp_path / "pins.json", td.drill_set()))] if arch == "arm64" else ["--store-ids", str(td.STORE_IDS)]
    assert ov.main(argv) == 0
    return out, sr


class Car(td.World):
    """test_sdv_drill.py's host with a databroker and the overspeed app: the speed is 0 while the parked log plays, and a
    whole play of the recording makes the running app warn and stop warning."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.player_exit_after = 3
        self.broker: Dict[str, Any] = {}
        self.versions: Dict[str, Tuple[str, str]] = {}
        self.asked_at: List[Tuple[str, Any]] = []        # what the player played when each app started
        self.limits = {"1.0.0": 50, "1.1.0": 30}
        self.warns = [True, False]                       # what IsWarning reads during a play, the last value kept
        self.play_reads = 0
        self.never_parked = False
        self.stale_image = False

    def running(self) -> str:
        return Path(self.procs[-1].cmd[-1]).name

    def speed(self) -> Optional[float]:
        return 0.0 if self.running() == "parked.log" and not self.never_parked else 12.5

    def runner(self, cmd: Sequence[str]) -> Done:
        cmd = list(cmd)
        if cmd[:3] == [self.ota_py, "-B", "-c"]:
            self.calls.append(("run", cmd))
            assert cmd[5] == "127.0.0.1:55555"
            if self.running() == "parked.log":
                self.play_reads = 0
            elif cmd[6:] == ["Vehicle.DualVm.Overspeed.IsWarning"]:
                self.play_reads += 1
                return Done(0, json.dumps({cmd[6]: self.warns[min(self.play_reads, len(self.warns)) - 1]}), "")
            return Done(0, json.dumps({p: self.speed() if p == "Vehicle.Speed" else self.broker.get(p) for p in cmd[6:]}), "")
        return super().runner(cmd)

    def app_started(self, img: str, version: str) -> None:
        assert self.updater is not None
        name = self.updater.entries[img]["name"]
        self.asked_at.append((name, self.speed()))
        state = "Vehicle.DualVm.AppState.OverspeedWarning."
        if name == HAZ:
            if self.broker:
                self.broker[state + "State"] = "stopping"
            self.app_log = ""
            return
        self.broker = {"Vehicle.DualVm.Overspeed.LimitKmh": self.limits[version], "Vehicle.DualVm.Overspeed.IsWarning": False,
                       state + "State": "ok", state + "ImageId": "sha256:" + "0" * 64 if self.stale_image else img}
        self.app_log = json.dumps({"event": "start", "limit_kmh": self.limits[version]}) + "\nnot json\n"



@pytest.fixture()
def car(tmp_path: Path, ota: Any, spool: Any, monkeypatch: pytest.MonkeyPatch, dr: Any) -> Car:               # noqa: F811
    return Car(tmp_path, ota, spool, monkeypatch, dr)


def go(ov: Any, car: Car, manifest: Path, sr: Path, extra: Sequence[str] = ()) -> int:
    return td.drill_run(ov, car, td.run_argv(car, manifest, sr, extra=extra))


# --- the manifest -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arch, transport", [("arm64", "local-build"), ("arm64", "ecr"), ("amd64", "local-build")])
def test_the_manifest_holds_both_apps_and_passes_the_updaters_check(ov: Any, tmp_path: Path, arch: str, transport: str) -> None:
    out, _sr = make_manifest(ov, tmp_path, arch, transport)
    comps = json.loads(out.read_text(encoding="utf-8"))["components"]
    assert [(c["name"], c["app_version"], c["class"]) for c in comps] == [
        (HAZ, "1.0.0", "app"), (OVER, "1.0.0", "app"), (OVER, "1.1.0", "app"), (OVER, "1.2.0", "app")]
    assert [c["image_id"] for c in comps[1:]] == [i.config_digest for i in app_set(arch).values()]
    if transport == "ecr":
        assert all(re.fullmatch(r"[^/]+/sdv-twin/%s@%s" % (c["name"], c["pull"]["manifest_digest"]), c["pull"]["ref"]) for c in comps)


@pytest.mark.parametrize("change", [{"arch": "amd64"}, {"app": HAZ}, {"format": 2}, {"images": {}}])
def test_an_images_file_of_another_kind_is_refused_and_writes_nothing(ov: Any, tmp_path: Path, change: Dict[str, Any]) -> None:
    sr, out = staged(tmp_path, "a1-metal"), tmp_path / "m.json"
    assert ov.main(["manifest", "--host-role", "a1-metal", "--arch", "arm64", "--transport", "local-build", "--stack-run", str(sr), "--out", str(out),
                    "--app-images", str(write_app_images(tmp_path / "a.json", **change))]) == 2
    assert not out.exists()


def test_an_ecr_digest_of_another_form_in_the_images_file_is_refused(ov: Any, tmp_path: Path) -> None:
    doc = json.loads(write_app_images(tmp_path / "a.json").read_text(encoding="utf-8"))
    doc["images"]["1.1.0"]["ecr_manifest_digest"] = "sha256:" + "g" * 64
    (tmp_path / "a.json").write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(ov.DrillError, match="the app images file's 1.1.0 ecr_manifest_digest is not sha256:<64 hex>"):
        ov.read_images(tmp_path / "a.json", "arm64")
    doc["images"]["1.1.0"]["ecr_manifest_digest"] = "sha256:" + "a" * 64
    (tmp_path / "a.json").write_text(json.dumps(doc), encoding="utf-8")
    assert ov.read_images(tmp_path / "a.json", "arm64")["1.1.0"]["ecr_manifest_digest"] == "sha256:" + "a" * 64


@pytest.mark.parametrize("case,why", [
    ("a host role the stack does not know", "--host-role nope: not one of stack.py's HOST_ROLES"),
    ("--out exists", "--out must be a new file in a directory that exists, outside the repo"),
    ("--out's directory does not exist", "--out must be a new file in a directory that exists, outside the repo"),
    ("--out inside the repo", "--out must be a new file in a directory that exists, outside the repo"),
    ("another role's stack run", "the stack run is another host role's, not a1-metal's"),
    ("--store-ids with arm64", "--store-ids is the amd64 images': arm64's come from --pins"),
    ("amd64 by ecr", "the amd64 images are the PC's local builds: --store-ids and --transport local-build, no --pins"),
    ("amd64 with --pins", "the amd64 images are the PC's local builds: --store-ids and --transport local-build, no --pins"),
    ("amd64 with no --app-images", "the pins are arm64's: --app-images names the amd64 images"),
])
def test_each_refusal_of_the_manifest_says_why_and_writes_nothing(ov: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str],
                                                                 case: str, why: str) -> None:
    """The exit alone does not tell them apart: most of these are refused further on as well, for another reason."""
    arch = "amd64" if case.startswith("amd64") else "arm64"
    role = "pc" if arch == "amd64" else "a1-metal"
    sr = staged(tmp_path, "pc" if case == "another role's stack run" else role)
    out = tmp_path / "manifest.json"
    if case == "--out exists":
        out.write_text("kept", encoding="utf-8")
    elif case == "--out's directory does not exist":
        out = tmp_path / "absent" / "manifest.json"
    elif case == "--out inside the repo":
        out = td.REPO / "LICENSE" / "manifest.json"                         # under a file: nothing could be written there
    argv = ["manifest", "--host-role", "nope" if case.startswith("a host role") else role, "--arch", arch,
            "--transport", "ecr" if case == "amd64 by ecr" else "local-build", "--stack-run", str(sr), "--out", str(out)]
    if case != "amd64 with no --app-images":
        argv += ["--app-images", str(write_app_images(tmp_path / "app-images.json", arch))]
    if arch == "arm64" or case == "amd64 with --pins":
        argv += ["--pins", str(td.write_pins(tmp_path / "pins.json", td.drill_set()))]
    if arch == "amd64" or case == "--store-ids with arm64":
        argv += ["--store-ids", str(td.STORE_IDS)]
    assert ov.main(argv, runner=lambda cmd: Done(0, "", "")) == 2
    assert capsys.readouterr().err == "overspeed.py manifest: refused: %s\n" % why
    assert out.read_text(encoding="utf-8") == "kept" if case == "--out exists" else not out.exists()


def _other(manifest: Dict[str, Any], case: str) -> Any:
    comps = manifest["components"]
    if case == "no manifest":
        return [manifest]
    if case == "components of another kind":
        manifest["components"] = {"a": 1}
    elif case == "an image twice":
        comps[2]["image_id"] = comps[1]["image_id"]
    elif case == "an image ID that is no digest":
        comps[2]["image_id"] = "sha256:" + "g" * 64
    elif case == "two transports":
        comps[3]["pull"] = {"via": "ecr"}
    elif case == "a transport of another name":
        for c in comps:
            c["pull"] = {"via": "tar"}
    elif case == "no host role":
        del manifest["host_role"]
    elif case == "another architecture":
        manifest["arch"] = "riscv64"
    return manifest


@pytest.mark.parametrize("case,why", [
    ("no manifest", "the manifest is not a host manifest"),
    ("components of another kind", "the manifest is not a host manifest"),
    ("an image twice", "the manifest's image IDs are not four different config digests"),
    ("an image ID that is no digest", "the manifest's image IDs are not four different config digests"),
    ("two transports", "the manifest's app entries do not share one transport (local-build or ecr)"),
    ("a transport of another name", "the manifest's app entries do not share one transport (local-build or ecr)"),
    ("no host role", "the manifest names no host role or architecture"),
    ("another architecture", "the manifest names no host role or architecture"),
])
def test_the_run_takes_no_manifest_of_another_shape(ov: Any, tmp_path: Path, case: str, why: str) -> None:
    good = json.loads(make_manifest(ov, tmp_path)[0].read_text(encoding="utf-8"))
    assert ov.switch_ids(json.loads(json.dumps(good)))["transport"] == "local-build"
    with pytest.raises(ov.DrillError, match="^" + re.escape(why) + "$"):
        ov.switch_ids(_other(good, case))


# --- the run ----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("arch", ["arm64", "amd64"])
def test_the_five_steps_switch_while_parked_and_the_limit_falls(ov: Any, car: Car, tmp_path: Path, arch: str) -> None:
    manifest, sr = make_manifest(ov, tmp_path, arch)
    assert go(ov, car, manifest, sr) == 0
    res = td.result(car)
    assert [(s["n"], s["app"], s["app_version"], s["result"], s["rollback"]) for s in res["steps"]] == TABLE
    assert res["app"] == OVER and res["verdict"] == "ok" and res["problems"] == []
    o = res["overspeed"]
    assert (o["verdict"], o["why"]) == ("ok", [])
    assert [(c["n"], c["limit_kmh"], c["log_limit_kmh"], c["warnings"]) for c in o["checks"][:3]] == [
        (2, 50, 50, [True, False]), (3, 30, 30, [True, False]), (4, 30, 30, [True, False])]
    assert o["checks"][3] == {"n": 5, "state": "stopping", "warning": False}
    assert car.asked_at and all(speed == 0 for _name, speed in car.asked_at)
    td.assert_the_end_ran(car)
    assert car.unexpected == [] and not (car.record / "parked.log").exists()


def test_a_car_that_does_not_stand_still_is_not_switched(ov: Any, car: Car, tmp_path: Path) -> None:
    manifest, sr = make_manifest(ov, tmp_path)
    car.never_parked = True
    assert go(ov, car, manifest, sr) == 1
    res = td.result(car)
    assert res["steps"] == [] and car.asked_at == [] and res["verdict"] == "not ok"
    assert not (car.spool / "desired.json").exists()
    assert any("not parked" in p for p in res["problems"])
    assert car.named().count("unit stop") == 1 and car.unit == "inactive"


@pytest.mark.parametrize("case, word", [("limit", "the limit is not 30"), ("warning", "did not go on and later off"),
                                        ("image", "AppState is not of the step's image"), ("play", "did not play through")])
def test_a_check_that_fails_is_not_ok_and_no_step_problem(ov: Any, car: Car, tmp_path: Path, case: str, word: str) -> None:
    manifest, sr = make_manifest(ov, tmp_path)
    if case == "limit":
        car.limits["1.1.0"] = 50
    elif case == "warning":
        car.warns = [True]
    elif case == "image":
        car.stale_image = True
    else:
        car.player_exit_after = None
    assert go(ov, car, manifest, sr) == 1
    res = td.result(car)
    assert res["overspeed"]["verdict"] == "not ok" and any(word in w for w in res["overspeed"]["why"]), res["overspeed"]["why"]
    assert [s["result"] for s in res["steps"]] == [row[3] for row in TABLE]


def test_a_stack_without_the_apps_signals_is_refused_before_anything_starts(ov: Any, car: Car, tmp_path: Path,
                                                                            capsys: pytest.CaptureFixture[str]) -> None:
    manifest, sr = make_manifest(ov, tmp_path, signals=False)
    assert go(ov, car, manifest, sr) == 2
    assert "SDV_APP_SIGNALS=overspeed-warning" in "".join(capsys.readouterr())
    assert "unit start" not in car.named() and car.procs == []


def test_a_bus_with_another_sender_is_refused_before_anything_starts(ov: Any, dr: Any, car: Car, tmp_path: Path,   # noqa: F811
                                                                     monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    manifest, sr = make_manifest(ov, tmp_path)
    td.another_sender(ov.drill, car.net, monkeypatch)
    assert go(ov, car, manifest, sr) == 2
    assert "something else already sends on vcan0" in "".join(capsys.readouterr())
    assert "unit start" not in car.named() and car.procs == []


def test_a_recording_that_opens_moving_and_the_hazard_check_are_refused(ov: Any, car: Car, tmp_path: Path,
                                                                       capsys: pytest.CaptureFixture[str]) -> None:
    manifest, sr = make_manifest(ov, tmp_path)
    capsys.readouterr()
    assert go(ov, car, manifest, sr, ["--hazard-check"]) == 2
    assert capsys.readouterr().err == "overspeed.py run: refused: --hazard-check is drill.py run's\n"
    (sr / "in" / "sigsim.log").write_text("(0.0) vcan0 0C8#01\n(9.0) vcan0 0C8#00\n", encoding="ascii")
    assert go(ov, car, manifest, sr) == 2
    assert car.procs == []


def test_the_hazard_drills_manifest_is_refused_here_and_this_one_there(ov: Any, dr: Any, car: Car, tmp_path: Path) -> None:   # noqa: F811
    with pytest.raises(dr.DrillError):
        dr.drill_ids(json.loads(make_manifest(ov, tmp_path)[0].read_text(encoding="utf-8")))
    (tmp_path / "h").mkdir()
    theirs, _sr = td.write_manifest(dr, tmp_path / "h", "a1-metal", "arm64")
    with pytest.raises(dr.DrillError):
        ov.switch_ids(json.loads(theirs.read_text(encoding="utf-8")))


def test_the_parked_log_is_the_standstill_over_and_over_with_rising_stamps(ov: Any, tmp_path: Path) -> None:
    text = ov.parked_log(staged(tmp_path, "pc") / "in" / "sigsim.log")
    stamps = [float(line[1:18]) for line in text.splitlines()]
    assert set(line.partition("#")[2].strip("0") for line in text.splitlines()) == {""}
    assert stamps[-1] >= ov.PARKED_S and all(0 < b - a < 0.03 for a, b in zip(stamps, stamps[1:]))


def test_the_constants_are_the_updaters_the_stacks_and_the_configs(ov: Any, ota: Any) -> None:               # noqa: F811
    assert ov.drill.KUKSA_ADDRESS == ota[0].KUKSA_ADDRESS
    assert '"app-%s.vss.json"' in td.STACK_FILE.read_text(encoding="utf-8") and ov.SIGNALS_FILE == "app-%s.vss.json" % OVER
    assert (ov.limit_of("1.0.0"), ov.limit_of("1.1.0")) == (50, 30)


# --- the build --------------------------------------------------------------------------------------------------------

class Store:
    """A Docker that builds app_set's images and takes the 1.2.0 the tool writes."""

    def __init__(self) -> None:
        self.calls: List[List[str]] = []
        self.contexts: List[Dict[str, bytes]] = []
        self.tags: Dict[str, Any] = {}
        self.saved: Dict[str, Path] = {}


def build(ov: Any, bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str = "") -> Tuple[Store, Dict[str, Any]]:   # noqa: F811
    """build_images on a stand-in Docker; `fault` names the one thing that goes wrong in it."""
    store, imgs = Store(), app_set()
    exe = tmp_path / "exe"
    exe.write_bytes(b"\x7fELF stand-in")

    def labelled(version: str) -> td.Img:
        cfg = td.config_doc("arm64", imgs[version].layers, version, ["/app/bin/sdv-overspeed-warning"])
        cfg["config"]["Labels"].update({"org.opencontainers.image.title": OVER, "sdv.cpp.sources_sha256": "f" * 64})
        return td.image_of(cfg, imgs[version].layers)

    class Docker:
        def run(self, argv: Sequence[str], timeout: float = 0) -> Done:
            argv = list(argv)
            store.calls.append(argv)
            if argv[0] == "buildx":
                version = next(a.split("=")[1] for a in argv if a.startswith("SDV_APP_VERSION="))
                store.contexts.append({p.name: p.read_bytes() for p in Path(argv[-1]).iterdir()})
                store.tags[argv[argv.index("-t") + 1]] = labelled(version)
            elif argv[0] == "load":
                store.saved["broken"] = tmp_path / "broken.tar"
                store.saved["broken"].write_bytes(Path(argv[2]).read_bytes())
            return Done(1 if fault == argv[0] + " fails" else 0, "", "no space left")

    def store_id(_docker: Any, tag: str) -> str:
        if tag in store.tags:
            return str(store.tags[tag].id)
        return "sha256:" + "9" * 64 if fault == "the tag names another image" else str(made["id"])

    made: Dict[str, str] = {}
    real_v3 = bd.v3_layout

    def v3_layout(*args: Any) -> Dict[str, str]:
        made.update(real_v3(*args))
        return made

    def prove(_docker: Any, sid: str, work: Path, arch: str) -> Tuple[Dict[str, Any], str, Path]:
        img = next((i for i in store.tags.values() if i.id == sid), None)
        path = work / (sid[7:19] + ".tar")
        if img is None:
            cfg = json.loads(bd.v3_config(store.tags["sdv-drill/overspeed-warning:1.1.0-arm64"].config))
            return cfg, "sha256:" + "8" * 64 if fault == "another config digest" else made["config_digest"], store.saved["broken"]
        td.save_tar(path, [img])
        return json.loads(img.config), img.config_digest, path

    monkeypatch.setattr(bd, "store_id", store_id)
    monkeypatch.setattr(bd, "prove", prove)
    monkeypatch.setattr(bd, "v3_layout", v3_layout)
    sources = "e" * 64 if fault == "other sources" else "f" * 64
    return store, ov.build_images(Docker(), lambda _p, _s, _c: ["1 lor word(s)"], tmp_path, "arm64", exe, sources)


def test_the_build_makes_the_broken_image_from_1_1_0_and_records_the_scan(ov: Any, bd: Any, tmp_path: Path,  # noqa: F811
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    store, rec = build(ov, bd, tmp_path, monkeypatch)
    assert list(rec["images"]) == ["1.0.0", "1.1.0", "1.2.0"] and len({i["id"] for i in rec["images"].values()}) == 3
    assert set(rec["scans"].values()) == {"not clean: 1 lor word(s)"}
    assert [json.loads(c["config.json"])["limit_kmh"] for c in store.contexts] == [50, 30]
    assert all(set(c) == {"Dockerfile", "config.json", "sdv-overspeed-warning"} for c in store.contexts)
    for argv in store.calls[:2]:
        assert {"--pull=false", "--network=none", "--provenance=false", "--sbom=false", "linux/arm64"} <= set(argv)


@pytest.mark.parametrize("fault,why", [
    ("buildx fails", "1.0.0's build: exit 1: no space left"),
    ("other sources", "1.0.0's label sdv.cpp.sources_sha256 is not " + "e" * 64),
    ("load fails", "1.2.0's load: exit 1: no space left"),
    ("the tag names another image", "names sha256:" + "9" * 64 + ", not the image written here"),
    ("another config digest", "1.2.0's config digest is not the one written here"),
])
def test_a_build_with_one_thing_wrong_gives_no_record(ov: Any, bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,   # noqa: F811
                                                      fault: str, why: str) -> None:
    with pytest.raises(bd.BuildError, match=re.escape(why)):
        build(ov, bd, tmp_path, monkeypatch, fault)


def test_a_build_context_inside_the_repo_is_never_staged(ov: Any, bd: Any, tmp_path: Path) -> None:   # noqa: F811
    exe = tmp_path / "exe"
    exe.write_bytes(b"\x7fELF stand-in")
    with pytest.raises(bd.BuildError, match="the staging directory is inside the repo"):
        ov.stage(td.REPO / "LICENSE" / "context", "1.0.0", exe)             # under a file: nothing could be written there


def _build_args(ov: Any, tmp_path: Path) -> Any:
    return ov.build_parser().parse_args(["build", "--arch", "arm64", "--app-images", str(tmp_path / "app-images.json")])


class NoDocker:
    def run(self, argv: Sequence[str], timeout: float = 0) -> Done:
        raise AssertionError("docker %s" % " ".join(argv))


def test_the_build_never_writes_over_an_images_file(ov: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(ov, "CPP_CACHE", tmp_path / "cache")
    (tmp_path / "app-images.json").write_text("kept", encoding="utf-8")
    assert ov.cmd_build(_build_args(ov, tmp_path), docker=NoDocker()) == 2
    assert capsys.readouterr().err == "overspeed.py build: refused: --app-images exists: it is never written over\n"
    assert (tmp_path / "app-images.json").read_text(encoding="utf-8") == "kept"


def test_the_build_refuses_a_work_directory_inside_the_repo(ov: Any, bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,   # noqa: F811
                                                            capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(ov, "binary", lambda arch: (tmp_path / "exe", "f" * 64))
    monkeypatch.setattr(bd, "WORK_ROOT", td.REPO / "LICENSE" / "drill-build")    # under a file: it could not be made
    assert ov.cmd_build(_build_args(ov, tmp_path), docker=NoDocker()) == 2
    assert capsys.readouterr().err == "overspeed.py build: refused: the work directory is inside the repo\n"
    assert not (tmp_path / "app-images.json").exists()


def test_a_binary_that_is_not_the_pin_is_refused(ov: Any, bd: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:   # noqa: F811
    monkeypatch.setattr(ov, "CPP_CACHE", tmp_path)
    with pytest.raises(bd.Refused, match="no arm64 binary"):
        ov.binary("arm64")
    pin = json.loads(td.IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]["arm64"][ov.BINARY]
    path = tmp_path / "arm64" / ov.BINARY / pin["sources_sha256"] / ov.BINARY
    path.parent.mkdir(parents=True)
    path.write_bytes(b"another")
    with pytest.raises(bd.Refused, match="not images.json's pin"):
        ov.binary("arm64")


# --- the gate ---------------------------------------------------------------------------------------------------------

def test_the_pins_are_the_pinned_binarys_and_the_gates_role_is_the_stacks(ov: Any) -> None:
    pins = json.loads(ov.PINS_FILE.read_text(encoding="utf-8"))
    binary = json.loads(td.IMAGES_FILE.read_text(encoding="utf-8"))["cppbuild"]["binaries"]["arm64"][ov.BINARY]
    assert pins["sources_sha256"] == binary["sources_sha256"] and set(pins["scans"].values()) == {"clean"}
    assert list(ov.read_images(ov.PINS_FILE, "arm64")) == list(ov.VERSIONS)
    assert 'CLOUD_GATE_ROLE = "%s"' % ov.GATE_ROLE in td.STACK_FILE.read_text(encoding="utf-8")


@pytest.mark.parametrize("role, arch, pinned", [("pc", "arm64", True), ("a1-metal", "arm64", True), ("pc", "amd64", True),
                                                ("c7g-vm", "arm64", False)])
def test_a_rehearsal_or_an_image_that_is_not_pinned_never_gives_a_pass(ov: Any, car: Car, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                                       role: str, arch: str, pinned: bool) -> None:
    manifest, sr = make_manifest(ov, tmp_path, arch, role=role)
    assert go(ov, car, manifest, sr) == 0
    if pinned and arch == "arm64":                       # else the committed pins, which are not this run's images
        monkeypatch.setattr(ov, "PINS_FILE", tmp_path / "app-images.json")
    out = tmp_path / "gate.json"
    assert ov.main(td.gate_argv(car.record, out, app_set(arch)["1.1.0"].config_digest)) == 1
    assert json.loads(out.read_text(encoding="utf-8"))["verdict"] == "FAIL"


def test_the_gate_passes_the_good_versions_only(ov: Any, dr: Any, rel: Any, car: Car, tmp_path: Path,                         # noqa: F811
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    manifest, sr = make_manifest(ov, tmp_path, role="c7g-vm")
    monkeypatch.setattr(ov, "PINS_FILE", tmp_path / "app-images.json")
    assert go(ov, car, manifest, sr) == 0
    res, imgs = car.record / "drill-result.json", app_set()

    def gate(image_id: str, name: str, result: Path = res) -> Tuple[int, Path]:
        out = tmp_path / name
        return ov.main(td.gate_argv(result, out, image_id)), out

    for v, verdict in (("1.0.0", "PASS"), ("1.1.0", "PASS"), ("1.2.0", "FAIL")):
        rc, out = gate(imgs[v].config_digest, v + ".json")
        doc = json.loads(out.read_text(encoding="utf-8"))
        assert (rc, doc["verdict"], doc["image_id"]) == (0 if verdict == "PASS" else 1, verdict, imgs[v].config_digest)
        assert rel.gate_record_problems(doc) == []
    doc = json.loads(res.read_text(encoding="utf-8"))
    doc["overspeed"]["verdict"] = "not ok"
    (tmp_path / "bad.json").write_text(json.dumps(doc), encoding="utf-8")
    assert gate(imgs["1.1.0"].config_digest, "bad-gate.json", tmp_path / "bad.json")[0] == 1
    assert dr.main(td.gate_argv(res, tmp_path / "other.json", imgs["1.1.0"].config_digest)) == 2      # the hazard gate
    assert dr.main(["compare", "--host", "a1-metal=" + str(car.record), "--host", "pc=" + str(car.record), "--out", str(tmp_path / "c")]) == 2
    doc.pop("app")
    (tmp_path / "hazard.json").write_text(json.dumps(doc), encoding="utf-8")
    assert gate(imgs["1.1.0"].config_digest, "h.json", tmp_path / "hazard.json")[0] == 2
    assert not (tmp_path / "other.json").exists() and not (tmp_path / "h.json").exists()
