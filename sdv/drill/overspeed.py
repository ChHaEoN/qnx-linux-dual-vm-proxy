#!/usr/bin/env python3
"""overspeed.py -- the second app through the drill: hard-brake-hazard to overspeed-warning and back, by the updater (sdv/drill).

Standard library only, on drill.py's own run, proofs and records and build_drill.py's own store calls.

    overspeed.py build    --arch arm64|amd64 --app-images FILE [--out FILE] [--docker PREFIX]
    overspeed.py manifest --host-role R --arch amd64|arm64 --transport local-build|ecr --stack-run DIR --out FILE
                          [--app-images FILE] [--pins FILE] [--store-ids FILE] [--recording DIR]
    overspeed.py run      (drill.py run's options, without --hazard-check)
    overspeed.py gate     --result R --record NAME --run-id ID --image-id ID --out FILE

EXIT STATUS  drill.py's: 0 done and every verdict ok, 1 it ran and a verdict is not ok (build: a build or proof
  failed), 2 a refusal.

BUILD  Three images of sdv/apps/overspeed-warning, tagged sdv-drill/overspeed-warning:<version>[-arm64]: 1.0.0 (config.json,
  limit 50) and 1.1.0 (config-1.1.0.json, limit 30), each built from the app's own Dockerfile and the C++ binary of that
  architecture out of build_image.py's cache (SDVCPP_CACHE), which must have images.json's pinned sha256; and 1.2.0, the
  broken one: 1.1.0 with only its entrypoint changed to one that exits at once (build_drill.py's v3). Each is proved from a
  save of its ID. FILE (outside the repo, created new) gets {format, app, arch, images.<version> {id, config_digest, tag},
  scans}. scans.<version> is sdv/arm64's A72 scan of an arm64 image, with arm64.py's REVIEWED: it is written down and does not fail the build, since
  this module has no route to an A72. Where it says "not clean" the image must not go to a1.metal before each word it
  counts is explained. No container is started and nothing is pulled.

MANIFEST  hard-brake-hazard 1.0.0 (arm64: --pins, by default drill-images.json; amd64: --store-ids) and the three above
  (--app-images, of the same architecture; arm64: by default the pins, overspeed-images.json),
  each class app and allowed the stack run's one scenario, then the updater's
  own check. ecr names <registry>/sdv-twin/<app>@<digest>, the digest a version's ecr_manifest_digest where the file holds
  one. No tar transport: the bare-metal harness carries drill.py's images only.

THE STEPS                              expected status after it                    the check while the recording plays
  1  the hazard app 1.0.0              hazard 1.0.0, null, applied                 none
  2  overspeed-warning 1.0.0           overspeed 1.0.0, null, applied              limit 50
  3  overspeed-warning 1.1.0           overspeed 1.1.0, null, applied              limit 30
  4  overspeed-warning 1.2.0, broken   overspeed 1.1.0, null, rolled-back          limit 30
  5  the hazard app 1.0.0              hazard 1.0.0, null, applied                 the overspeed app said stopping, no warning

A SWITCH ONLY WHILE PARKED  The player plays a log of the recording's own opening standstill (its leading frames, all of
  zeros) around every switch, and a step's record is written only once the databroker's Vehicle.Speed reads 0; a speed that
  does not reach 0 within PARK_WAIT_S is a problem and the step is not asked. The updater holds the same rule itself when
  its manifest has an `ota` section; this manifest has none.

THE CHECK  After steps 2 to 4 the staged recording plays through once. Meanwhile the databroker's IsWarning is read once a
  poll (the app's log does not hold it); then LimitKmh and the AppState's ImageId, which must be the step's, and the
  limit in the app container's own log.
  drill-result.json gains `app`, each step's `app`, and `overspeed` {checks, verdict, why}: ok only when every limit is the
  version's in both places and every check's warning went on and later off.

THE SIGNALS  The app's own signals must be in the databroker (SDV_APP_SIGNALS=overspeed-warning when the stack is started):
  a stack run without the staged file is refused before anything starts.

GATE  drill.py's sdv-ota-gate/1 record for one image of this app: PASS only when the run and its overspeed verdict are ok,
  --image-id is the 1.0.0 or 1.1.0 that overspeed-images.json pins (the arm64 `build`'s file, committed beside this one),
  exactly one step applied it, and the run's host role is the cloud gate's. A run on the PC gives FAIL, whatever it ran.

Does not demonstrate: what drill.py's own list says; that the warning is right on a road; anything on the Orin.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.append(str(HERE))
import build_drill  # noqa: E402
import drill  # noqa: E402

DrillError = drill.DrillError
APP = "overspeed-warning"
APP_DIR = drill.REPO / "sdv" / "apps" / APP
BINARY = "sdv-overspeed-warning"
CPP_CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
CONFIGS = {"1.0.0": "config.json", "1.1.0": "config-1.1.0.json"}
BROKEN = "1.2.0"
VERSIONS = ("1.0.0", "1.1.0", BROKEN)
HAZARD_VERSION = "1.0.0"
TAG = "sdv-drill/overspeed-warning:%s"
TRANSPORTS = ("local-build", "ecr")
PINS_FILE = HERE / "overspeed-images.json"
GATE_ROLE = "c7g-vm"                                  # stack.py's CLOUD_GATE_ROLE, held equal by a test
SIGNALS_FILE = "app-overspeed-warning.vss.json"      # what stack.py stages into in/ for SDV_APP_SIGNALS=overspeed-warning
LIMIT, WARNING = "Vehicle.DualVm.Overspeed.LimitKmh", "Vehicle.DualVm.Overspeed.IsWarning"
STATE, IMAGE = ("Vehicle.DualVm.AppState.OverspeedWarning." + leaf for leaf in ("State", "ImageId"))
PARKED_LOG = "parked.log"
PARKED_S = 60.0                 # a design value: the parked log's length, so a health check meets one restart of the player at most
PARK_WAIT_S = 30.0              # a design value: how long the databroker's speed may take to read 0
Expected = Tuple[Optional[str], Optional[str], str, Optional[str], bool]
# (n, asks, the app asked for, its version, the app that runs after it, the expected status)
STEPS: Tuple[Tuple[int, str, str, str, str, Expected], ...] = (
    (1, "the hazard app", drill.APP, HAZARD_VERSION, drill.APP, (HAZARD_VERSION, None, "applied", None, False)),
    (2, "overspeed-warning 1.0.0", APP, "1.0.0", APP, ("1.0.0", None, "applied", None, False)),
    (3, "overspeed-warning 1.1.0", APP, "1.1.0", APP, ("1.1.0", None, "applied", None, False)),
    (4, "overspeed-warning 1.2.0 (broken)", APP, BROKEN, APP, ("1.1.0", None, "rolled-back", None, True)),
    (5, "the hazard app again", drill.APP, HAZARD_VERSION, drill.APP, (HAZARD_VERSION, None, "applied", None, False)))


def limit_of(version: str) -> int:
    """The version's limit, from the config its image is built with."""
    return int(json.loads((APP_DIR / CONFIGS[version]).read_text(encoding="utf-8"))["limit_kmh"])


# --- the images -------------------------------------------------------------------------------------------------------

def read_images(path: Any, arch: str) -> Dict[str, Dict[str, str]]:
    """The three versions' {id, config_digest[, ecr_manifest_digest]} from the file `build` wrote, of this architecture."""
    doc = drill.read_json(path, "the app images file")
    if not isinstance(doc, dict) or doc.get("format") != 1 or doc.get("app") != APP or not isinstance(doc.get("images"), dict):
        raise DrillError("the app images file is not overspeed.py build's (format 1, app %s)" % APP)
    if doc.get("arch") != arch:
        raise DrillError("the app images file holds %s images, not %s" % (doc.get("arch"), arch))
    out = {v: drill._pair(doc["images"].get(v), "id", "the app images file's %s" % v) for v in VERSIONS}
    drill._distinct(out, "the app images file")
    for v in VERSIONS:
        ecr = doc["images"][v].get("ecr_manifest_digest")
        if ecr is not None:
            if not drill.digest_ok(ecr):
                raise DrillError("the app images file's %s ecr_manifest_digest is not sha256:<64 hex>" % v)
            out[v]["ecr_manifest_digest"] = ecr
    return out


def binary(arch: str) -> Tuple[Path, str]:
    """(the cached binary of images.json's pin, the digest of its sources), its sha256 the pin's; Refused otherwise."""
    pin = drill.read_json(drill.IMAGES_FILE, "images.json")["cppbuild"]["binaries"][arch][BINARY]
    path = CPP_CACHE / arch / BINARY / pin["sources_sha256"] / BINARY
    if not path.is_file():
        raise build_drill.Refused("no %s binary of the pinned sources in the C++ build's cache: build it with sdv/cpp/build_image.py" % arch)
    if drill.sha256_file(path) != "sha256:" + pin["sha256"]:
        raise build_drill.Refused("the cached %s binary is not images.json's pin" % arch)
    return path, str(pin["sources_sha256"])


def stage(ctx: Path, version: str, exe: Path) -> None:
    """One version's build context: the app's Dockerfile, the binary and the version's config as config.json."""
    if drill.inside_repo(ctx):
        raise build_drill.BuildError("the staging directory is inside the repo")
    for src, name, mode in ((APP_DIR / "Dockerfile", "Dockerfile", 0o644), (exe, BINARY, 0o755), (APP_DIR / CONFIGS[version], "config.json", 0o644)):
        shutil.copyfile(str(src), str(ctx / name))
        os.chmod(str(ctx / name), mode)
        os.utime(str(ctx / name), (0, 0))                 # the same files give the same layers


def image_problems(cfg: Dict[str, Any], version: str, sources: str) -> List[str]:
    """Why a built image's config is not what the Dockerfile and the build arguments say."""
    c = cfg.get("config") or {}
    labels = c.get("Labels") or {}
    want = {"org.opencontainers.image.version": version, "org.opencontainers.image.title": APP, "sdv.cpp.sources_sha256": sources}
    out = ["%s's label %s is not %s" % (version, k, v) for k, v in want.items() if labels.get(k) != v]
    if c.get("User") != "10001:10001" or c.get("Entrypoint") != ["/app/bin/" + BINARY]:
        out.append("%s's user or entrypoint is not the Dockerfile's" % version)
    return out


def a72_scan(path: str, image_id: str, config_digest: str) -> List[str]:
    """sdv/arm64's gate on one saved image of the app: a64scan's clean() after arm64.py's REVIEWED, and the object floor."""
    import arm64
    r = build_drill.a64scan.scan_saved_image(path, image_id, config_digest)
    rest, taken, why = arm64.reviewed_split(r, APP)
    out = build_drill.a64scan.clean(rest) + why
    if rest["objects"] < build_drill.SCAN_FLOOR_OBJECTS:
        out.append("below the floor: %d objects, the floor is %d" % (rest["objects"], build_drill.SCAN_FLOOR_OBJECTS))
    print("overspeed.py: scanned %s: %s; set aside as reviewed: %s" % (image_id, "; ".join(out) or "clean", [t["path"] for t in taken]), flush=True)
    return out


def scanned(scan: Optional[build_drill.Scan], path: Path, sid: str, cd: str) -> str:
    """The A72 scan's answer, recorded and not a gate: no route of this module leads to an A72."""
    if scan is None:
        return "not scanned (amd64)"
    problems = scan(str(path), sid, cd)
    return "not clean: " + "; ".join(problems) if problems else "clean"


def build_images(docker: Any, scan: Optional[build_drill.Scan], work: Path, arch: str, exe: Path, sources: str) -> Dict[str, Any]:
    """1.0.0 and 1.1.0 built, 1.2.0 made from 1.1.0 and loaded; each proved, the arm64 ones' scan recorded."""
    suffix = "-arm64" if arch == "arm64" else ""
    images: Dict[str, Dict[str, str]] = {}
    scans: Dict[str, str] = {}
    argv = ["buildx", "build", "-q", "--platform", build_drill.ARM64_PLATFORM, "--load"] if arch == "arm64" else ["build", "-q"]
    for version in CONFIGS:
        ctx = work / ("context-" + version)
        ctx.mkdir()
        stage(ctx, version, exe)
        tag = TAG % (version + suffix)
        r = docker.run(argv + ["--provenance=false", "--sbom=false", "--pull=false", "--network=none", "--build-arg", "SDV_APP_VERSION=" + version,
                               "--build-arg", "SDV_SOURCES_SHA256=" + sources, "-t", tag, str(ctx)], timeout=build_drill.BUILD_TIMEOUT_S)
        if r.returncode != 0:
            raise build_drill.BuildError("%s's build: exit %d: %s" % (version, r.returncode, build_drill.tail(r.stderr or r.stdout, 1500)))
        sid = build_drill.store_id(docker, tag)
        cfg, cd, path = build_drill.prove(docker, sid, work, arch)
        bad = image_problems(cfg, version, sources)
        if bad:
            raise build_drill.BuildError("; ".join(bad))
        scans[version] = scanned(scan, path, sid, cd)
        images[version] = {"id": sid, "config_digest": cd, "tag": tag}
    tag = TAG % (BROKEN + suffix)
    made = build_drill.v3_layout(path, sid, work / "broken.tar", tag)
    r = docker.run(["load", "-i", str(work / "broken.tar")], timeout=build_drill.SAVE_TIMEOUT_S)
    if r.returncode != 0:
        raise build_drill.BuildError("%s's load: exit %d: %s" % (BROKEN, r.returncode, build_drill.tail(r.stderr or r.stdout)))
    bid = build_drill.store_id(docker, tag)
    if bid != made["id"]:
        raise build_drill.BuildError("%s names %s, not the image written here (%s)" % (tag, bid, made["id"]))
    bcfg, bcd, bpath = build_drill.prove(docker, bid, work, arch)
    bad = build_drill.config_problems(cfg, bcfg)
    if bad or bcd != made["config_digest"]:
        raise build_drill.BuildError("; ".join(bad) or "%s's config digest is not the one written here" % BROKEN)
    scans[BROKEN] = scanned(scan, bpath, bid, bcd)
    images[BROKEN] = {"id": bid, "config_digest": bcd, "tag": tag}
    return {"format": 1, "app": APP, "arch": arch, "sources_sha256": sources, "images": images, "scans": scans}


def cmd_build(a: argparse.Namespace, docker: Any = None, scan: Optional[build_drill.Scan] = None) -> int:
    try:
        out = build_drill.outside(a.app_images, "--app-images")
        if os.path.lexists(str(out)):
            raise build_drill.Refused("--app-images exists: it is never written over")
        rec_out = build_drill.outside(a.out, "--out") if a.out else None
        exe, sources = binary(a.arch)
        root = build_drill.WORK_ROOT
        if drill.inside_repo(root):
            raise build_drill.Refused("the work directory is inside the repo")
        d = docker if docker is not None else build_drill.Docker(a.docker)
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="overspeed-", dir=str(root)) as w:
            rec = build_images(d, (scan or a72_scan) if a.arch == "arm64" else None, Path(w), a.arch, exe, sources)
        if rec_out is not None:
            drill.write_json(rec_out, dict(rec, finished_utc=build_drill.utc_now()))
        drill.write_json(out, rec)
        print(json.dumps(rec, indent=1))
        return 0
    except (build_drill.Refused, DrillError) as exc:
        print("overspeed.py build: refused: %s" % exc, file=sys.stderr)
        return 2
    except (build_drill.BuildError, build_drill.a64scan.ScanError, OSError, KeyError, TypeError, ValueError) as exc:
        print("overspeed.py build: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 1


# --- the manifest -----------------------------------------------------------------------------------------------------

def entry(app: str, version: str, pin: Dict[str, str], transport: str, scenario: str) -> Dict[str, Any]:
    pull: Dict[str, Any] = {"via": "local-build", "store_id": pin["id"]}
    if transport == "ecr":
        md = pin.get("ecr_manifest_digest", pin["id"])
        pull = {"via": "ecr", "ref": "%s/sdv-twin/%s@%s" % (drill.REGISTRY_PLACEHOLDER, app, md), "manifest_digest": md}
    return {"name": app, "class": "app", "form": "container", "image_id": pin["config_digest"], "pull": pull, "app_version": version,
            "allowed_scenarios": [scenario], "added": drill.today()}


def cmd_manifest(a: argparse.Namespace, runner: drill.Runner) -> int:
    try:
        if a.host_role not in drill.host_roles():
            raise DrillError("--host-role %s: not one of stack.py's HOST_ROLES" % a.host_role)
        out, stack_run = drill.abspath(a.out), drill.abspath(a.stack_run)
        if drill.inside_repo(out) or not out.parent.is_dir() or os.path.lexists(str(out)):
            raise DrillError("--out must be a new file in a directory that exists, outside the repo")
        if drill.stack_manifest(stack_run).get("host_role") != a.host_role:
            raise DrillError("the stack run is another host role's, not %s's" % a.host_role)
        if a.arch == "arm64":
            if a.store_ids is not None:
                raise DrillError("--store-ids is the amd64 images': arm64's come from --pins")
            hazard = drill.read_pins(a.pins if a.pins is not None else drill.PINS_FILE)[HAZARD_VERSION]
        else:
            if a.pins is not None or a.store_ids is None or a.transport != "local-build":
                raise DrillError("the amd64 images are the PC's local builds: --store-ids and --transport local-build, no --pins")
            hazard = drill.read_store_ids(a.store_ids)[0][HAZARD_VERSION]
        if a.app_images is None and a.arch != "arm64":
            raise DrillError("the pins are arm64's: --app-images names the amd64 images")
        apps = read_images(a.app_images if a.app_images is not None else PINS_FILE, a.arch)
        scenario = drill.scenario_entry(stack_run, drill.abspath(a.recording) if a.recording is not None else None)
        comps = [entry(drill.APP, HAZARD_VERSION, hazard, a.transport, scenario["name"])]
        comps += [entry(APP, v, apps[v], a.transport, scenario["name"]) for v in VERSIONS]
        drill.write_json(out, {"manifest_version": 1, "bench": True, "host_role": a.host_role, "arch": a.arch, "written": drill.today(),
                               "components": comps, "scenarios": [scenario]})
    except DrillError as exc:
        print("overspeed.py manifest: refused: %s" % exc, file=sys.stderr)
        return 2
    r = runner([sys.executable, "-B", str(drill.OTA_LITE), "check", "--manifest", str(out), "--host-role", a.host_role, "--arch", a.arch])
    for line in ((r.stdout or "") + (r.stderr or "")).splitlines():
        print("overspeed.py manifest: %s" % line)
    return int(r.returncode)


def switch_ids(m: Any) -> Dict[str, Any]:
    """The image IDs the steps ask for, by (app, version), and the transport; DrillError for another manifest."""
    if not isinstance(m, dict) or not isinstance(m.get("components"), list):
        raise DrillError("the manifest is not a host manifest")
    apps = [c for c in m["components"] if isinstance(c, dict) and c.get("class") == "app"]
    ids: Dict[Any, Any] = {(c.get("name"), c.get("app_version")): c.get("image_id") for c in apps}
    want = {(drill.APP, HAZARD_VERSION)} | {(APP, v) for v in VERSIONS}
    if len(apps) != len(want) or set(ids) != want:
        raise DrillError("the manifest's app entries are not %s %s and the three versions of %s" % (drill.APP, HAZARD_VERSION, APP))
    if not all(drill.digest_ok(i) for i in ids.values()) or len(set(ids.values())) != len(ids):
        raise DrillError("the manifest's image IDs are not four different config digests")
    vias = {str((c.get("pull") or {}).get("via")) for c in apps}
    if len(vias) != 1 or not vias <= set(TRANSPORTS):
        raise DrillError("the manifest's app entries do not share one transport (local-build or ecr)")
    if m.get("host_role") is None or m.get("arch") not in drill.ARCHES:
        raise DrillError("the manifest names no host role or architecture")
    return dict(ids, transport=vias.pop())


# --- the run ----------------------------------------------------------------------------------------------------------

def parked_log(log: Path) -> str:
    """A candump log of PARKED_S or more made of `log`'s opening standstill: its leading frames, every byte of theirs zero,
    over and over. DrillError when it does not open with half a second of them."""
    frames: List[Tuple[float, str]] = []
    with open(str(log), encoding="utf-8", errors="replace") as f:
        for line in f:
            stamp = drill._CANDUMP_TS.match(line)
            rest = line[stamp.end():].strip() if stamp else ""
            if stamp is None or not rest.partition("#")[2] or rest.partition("#")[2].strip("0"):
                break
            frames.append((float(stamp.group(1)), rest))
    span = frames[-1][0] - frames[0][0] if frames else 0.0
    if span < 0.5:
        raise DrillError("the staged recording does not open at a standstill: there is nothing to park the car with")
    period = span + min(b - a for (a, _x), (b, _y) in zip(frames, frames[1:]) if b > a)
    return "".join("(%017.6f) %s\n" % (t - frames[0][0] + k * period, rest)
                   for k in range(int(PARKED_S / period) + 1) for t, rest in frames)


def app_log(text: str) -> Optional[int]:
    """The limit its start says, from the app container's own log."""
    limit: Optional[int] = None
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("event") == "start":
            limit = e.get("limit_kmh")
    return limit


def verdict_of(checks: Sequence[Dict[str, Any]]) -> Tuple[str, List[str]]:
    why: List[str] = []
    for n, _asks, _app, _version, after, expected in STEPS[1:]:
        c = next((x for x in checks if x["n"] == n), None)
        if c is None:
            why.append("step %d: its check did not run" % n)
        elif after != APP:
            if c["state"] != "stopping" or c["warning"] is not False:
                why.append("step %d: the overspeed app did not leave stopping and no warning in the databroker" % n)
        else:
            want = limit_of(str(expected[0]))
            if not c["played_through"]:
                why.append("step %d: the recording did not play through in full" % n)
            if c["databroker_image_id"] != c["image_id"]:
                why.append("step %d: the databroker's AppState is not of the step's image" % n)
            if c["limit_kmh"] != want or c["log_limit_kmh"] != want:
                why.append("step %d: the limit is not %d in the databroker and in the app's log" % (n, want))
            if not drill.true_then_false(c["warnings"]):
                why.append("step %d: the warning did not go on and later off" % n)
    return ("ok" if not why else "not ok"), why


class SwitchRun(drill.Run):
    """drill.py's run with this module's steps: the car parked around every switch, and the overspeed app's check after it."""

    def __init__(self, *args: Any) -> None:
        super().__init__(*args)
        self.app_of = {n: after for n, _a, _app, _v, after, _e in STEPS}
        self.checks: List[Dict[str, Any]] = []
        self.warnings: Optional[List[bool]] = None      # while a check plays: each new value of IsWarning, in order

    def tick(self) -> None:
        super().tick()
        if self.warnings is not None:
            on = self.leaves(WARNING)[WARNING]
            if isinstance(on, bool) and self.warnings[-1:] != [on]:
                self.warnings.append(on)

    def read_ids(self, m: Dict[str, Any]) -> Dict[str, Any]:
        return switch_ids(m)

    def expected(self, n: int) -> Expected:
        return next(e for k, _a, _app, _v, _after, e in STEPS if k == n)

    def step_count(self) -> int:
        return len(STEPS)

    def records(self) -> List[Tuple[int, str, Dict[str, Optional[str]]]]:
        ids: Dict[Any, Any] = self.ids
        return [(n, asks, {"image_id": ids[app, version], "scenario": None}) for n, asks, app, version, _after, _e in STEPS]

    def refusals(self) -> List[str]:
        out = super().refusals()
        log = self.stack_run / "in" / "sigsim.log"
        if not (self.stack_run / "in" / SIGNALS_FILE).is_file():
            out.append("the stack's databroker has not the app's signals: start the stack with SDV_APP_SIGNALS=%s" % APP)
        if log.is_file():
            try:
                parked_log(log)
                self.hold_s = drill.hold_bound_s(log)
            except DrillError as exc:
                out.append(str(exc))
        return out

    def first_log(self) -> Path:
        path = self.record / PARKED_LOG
        path.write_text(parked_log(self.stack_run / "in" / "sigsim.log"), encoding="ascii")
        return path

    def play(self, log: Path) -> None:
        assert self.player is not None
        if not self.player.play(self.player_cmd(log)):
            raise DrillError("the player did not end when it was stopped")

    def parked(self) -> bool:
        """The parked log playing and the databroker's speed read as 0, within PARK_WAIT_S."""
        return self.wait_speed(lambda v: v == 0, PARK_WAIT_S)

    def step(self, n: int, asks: str, rec: Dict[str, Optional[str]]) -> None:
        if not self.parked():
            raise DrillError("the car is not parked: the databroker's speed did not read 0, so the switch is not asked")
        super().step(n, asks, rec)
        st = self.steps[-1]
        st["app"] = {c["image_id"]: c["name"] for c in self.m["components"] if c.get("class") == "app"}.get(st["image_id"])
        if st["app"] != self.app_of[n]:
            self.problems.append("step %d (%s): the app that runs is %s, the table's is %s" % (n, asks, st["app"], self.app_of[n]))
        elif self.app_of[n] == APP:
            self.check(n, st["image_id"])
        elif n > 1:
            got = self.leaves(STATE, WARNING)
            self.checks.append({"n": n, "state": got[STATE], "warning": got[WARNING]})

    def check(self, n: int, image_id: str) -> None:
        """The staged recording once in full, what the app made of it, and the car parked again."""
        assert self.player is not None
        c: Dict[str, Any] = {"n": n, "image_id": image_id, "hold_bound_s": self.hold_s}
        since = self.player.starts
        self.play(self.stack_run / "in" / "sigsim.log")
        self.warnings = []
        c["played_through"] = self.hold(since)
        c["warnings"], self.warnings = self.warnings, None
        got = self.leaves(LIMIT, IMAGE)
        log = self.docker_log([drill.APP_CONTAINER])
        c["databroker_image_id"], c["limit_kmh"] = got[IMAGE], got[LIMIT]
        c["log_limit_kmh"] = app_log(log or "")
        self.checks.append(c)
        print("overspeed.py run: step %d: limit %s in the databroker, %s in the log, warnings %s"
              % (n, c["limit_kmh"], c["log_limit_kmh"], c["warnings"]), flush=True)
        self.play(self.record / PARKED_LOG)

    def end(self) -> None:
        super().end()
        try:
            (self.record / PARKED_LOG).unlink()
        except OSError:
            pass

    def result(self) -> Dict[str, Any]:
        verdict, why = verdict_of(self.checks)
        out = super().result()
        return dict(out, app=APP, overspeed={"checks": self.checks, "verdict": verdict, "why": why})


# --- the gate ---------------------------------------------------------------------------------------------------------

def gate_problems(res: Dict[str, Any], images: Dict[str, Dict[str, str]], image_id: str) -> List[str]:
    """Why the run is no PASS for `image_id`: [] only when it ran as the cloud gate's host, both verdicts are ok, the image
    is a good version's of the pins `images`, and exactly one step applied it."""
    why = []
    if res.get("host_role") != GATE_ROLE or res.get("arch") != "arm64":
        why.append("the run is not the cloud gate's (host role %s, arm64)" % GATE_ROLE)
    if res.get("verdict") != "ok":
        why.append("the run's verdict is not ok")
    if (res.get("overspeed") or {}).get("verdict") != "ok":
        why.append("the overspeed check's verdict is not ok")
    if image_id not in [images[v]["config_digest"] for v in CONFIGS]:
        why.append("--image-id is not the pins' %s" % " or ".join(CONFIGS))
    if len([s for s in res["steps"] if isinstance(s, dict) and s.get("result") == "applied" and s.get("image_id") == image_id]) != 1:
        why.append("no one step applied --image-id")
    return why


def cmd_gate(a: argparse.Namespace) -> int:
    return drill.cmd_gate(a, app=APP, problems=lambda res, image_id: gate_problems(res, read_images(PINS_FILE, "arm64"), image_id))


# --- command line -----------------------------------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="overspeed.py", description="the overspeed app through the update path (sdv/drill)")
    base = drill.build_parser()
    theirs = next(a for a in base._actions if isinstance(a, argparse._SubParsersAction)).choices
    sub = p.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build", help="the app's 1.0.0, 1.1.0 and broken 1.2.0 for one architecture")
    b.add_argument("--arch", required=True, choices=drill.ARCHES)
    b.add_argument("--app-images", required=True, help="the images file to write, new and outside the repo")
    b.add_argument("--out", default=None, help="also write the build record here")
    b.add_argument("--docker", default="docker")
    m = sub.add_parser("manifest", help="write one host's manifest of the two apps and run the updater's check on it")
    for opt in ("--host-role", "--stack-run", "--out"):
        m.add_argument(opt, required=True)
    m.add_argument("--arch", required=True, choices=drill.ARCHES)
    m.add_argument("--transport", required=True, choices=TRANSPORTS)
    for opt in ("--app-images", "--pins", "--store-ids", "--recording"):
        m.add_argument(opt, default=None)
    sub.add_parser("run", parents=[theirs["run"]], add_help=False, help="the five steps against a running stack and the updater")
    sub.add_parser("gate", parents=[theirs["gate"]], add_help=False, help="the sdv-ota-gate/1 record for one image of the app")
    return p


def main(argv: Optional[Sequence[str]] = None, runner: Optional[drill.Runner] = None, popen: Optional[Callable[[Sequence[str]], Any]] = None,
         clock: Optional[Callable[[], float]] = None, sleep: Optional[Callable[[float], None]] = None) -> int:
    a = build_parser().parse_args(argv)
    if a.cmd == "build":
        return cmd_build(a)
    if a.cmd == "manifest":
        return cmd_manifest(a, runner or drill.default_runner)
    if a.cmd == "gate":
        return cmd_gate(a)
    if a.hazard_check:
        print("overspeed.py run: refused: --hazard-check is drill.py run's", file=sys.stderr)
        return 2
    return drill.cmd_run(a, runner or drill.default_runner, popen or drill.default_popen, clock or time.monotonic, sleep or time.sleep,
                         run=SwitchRun, second="overspeed")


if __name__ == "__main__":
    drill.install_signals()
    sys.exit(main())
