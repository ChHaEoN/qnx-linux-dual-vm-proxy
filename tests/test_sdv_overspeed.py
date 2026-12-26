"""The overspeed-warning app: its binary (sdv/cpp/overspeed) and its image's files (sdv/apps/overspeed-warning).

Everywhere: the package's target, its pins against this tree's sources, the signal file against the AppState schema and
the hazard app's generated branch, the two configs, the Dockerfile, and the stack's SDV_APP_SIGNALS that loads the
file. In WSL, against the amd64 binaries of this tree's sources: the refused starts; the decision, its hold and
hysteresis, the freshness bound and the heartbeat, one step at a time on the -test variant's virtual clock against
test_sdv_carstate's fake databroker; and ota-lite's own health check on what it wrote. The skips are
test_sdv_carstate's: with SDVCPP_REQUIRED=1 each is a failure.

Every value is a design value or a made-up speed; nothing is a result. What this does not show: the arm64 binary run, the
image run by ota-lite, or any timing.
"""
import importlib.util
import json
import re
import signal
import socket
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import test_sdv_carstate as cs
from test_sdv_carstate import bi, broker, grpc_python  # noqa: F401  (fixtures)

REPO = Path(__file__).resolve().parent.parent
PKG = REPO / "sdv" / "cpp" / "overspeed"
APP = REPO / "sdv" / "apps" / "overspeed-warning"
TARGET = "sdv-overspeed-warning"
IMAGE_ID = "sha256:" + "ab" * 32
BRANCH = "Vehicle.DualVm.AppState.OverspeedWarning"
WARNING, LIMIT = "Vehicle.DualVm.Overspeed.IsWarning", "Vehicle.DualVm.Overspeed.LimitKmh"
MS = 1_000_000


def load_health():
    ota = REPO / "sdv" / "ota"
    if str(ota) not in sys.path:
        sys.path.insert(0, str(ota))
    spec = importlib.util.spec_from_file_location("overspeed_ota_health", str(ota / "ota_health.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def binaries(bi, target):                                                                                    # noqa: F811
    if not sys.platform.startswith("linux"):
        cs.skip_or_fail("the C++ binaries run in WSL Ubuntu-24.04 only")
    d = cs.CACHE_ROOT / "amd64" / target / bi.sources_sha256(target)
    out = {"real": d / target, "test": d / (target + "-test")}
    for p in out.values():
        if not p.is_file():
            cs.skip_or_fail("no %s: build it with sdv/cpp/build_image.py" % p)
    return out


@pytest.fixture(scope="module")
def cpp(bi):                                                                                                 # noqa: F811
    return binaries(bi, TARGET)


# --- the files ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("target, pkg", [(TARGET, "overspeed"), ("sdv-cockpit-push", "cockpitpush")])
def test_each_new_target_is_discovered_and_pinned_at_this_trees_sources(bi, target, pkg):                   # noqa: F811
    assert bi.discover_targets()[target] == pkg
    pins = cs.images()["cppbuild"]["binaries"]
    for arch in ("amd64", "arm64"):
        assert pins[arch][target]["sources_sha256"] == bi.sources_sha256(target), arch
        cached = cs.CACHE_ROOT / arch / target / bi.sources_sha256(target) / target
        if cached.is_file():
            assert cs.hashlib.sha256(cached.read_bytes()).hexdigest() == pins[arch][target]["sha256"], arch


def test_the_signal_file_is_the_hazard_apps_branch_and_the_two_result_leaves():
    vss = json.loads((APP / "appstate.vss.json").read_text(encoding="utf-8"))
    dualvm = vss["Vehicle"]["children"]["DualVm"]["children"]
    schema = json.loads((REPO / "sdv/apps/hard-brake-hazard/appstate.schema.json").read_text(encoding="utf-8"))
    leaves = dualvm["AppState"]["children"]["OverspeedWarning"]["children"]
    assert sorted(leaves) == sorted(p["x-vss-leaf"].split(" ")[0].rsplit(".", 1)[1] for p in schema["properties"].values())
    other = json.loads((REPO / "sdv/apps/vehicle-view/appstate.vss.json").read_text(encoding="utf-8"))
    assert leaves == other["Vehicle"]["children"]["DualVm"]["children"]["AppState"]["children"]["VehicleView"]["children"]
    result = dualvm["Overspeed"]["children"]
    assert {k: (v["type"], v["datatype"]) for k, v in result.items()} == {
        "IsWarning": ("sensor", "boolean"), "LimitKmh": ("sensor", "uint8")}
    branch, fields = load_health().leaf_fields("overspeed-warning")
    assert branch == BRANCH and sorted(fields) == sorted(BRANCH + "." + leaf for leaf in leaves)


@pytest.fixture
def staged(tmp_path, monkeypatch):
    """The stack module and an in/ directory holding a small catalogue."""
    if str(REPO / "sdv" / "stack") not in sys.path:
        monkeypatch.syspath_prepend(str(REPO / "sdv" / "stack"))
    import stack
    leaf = {"type": "sensor", "datatype": "float", "description": "x"}
    (tmp_path / stack.SIGSIM_CATALOGUE).write_text(json.dumps(
        {"Vehicle": {"type": "branch", "description": "x", "children": {"Speed": leaf}}}), encoding="utf-8")
    monkeypatch.delenv(stack.APP_SIGNALS_ENV, raising=False)
    return stack, tmp_path, monkeypatch


def test_the_stack_loads_an_apps_signals_only_when_named(staged):
    stack, in_dir, env = staged
    assert stack.stage_app_signals(in_dir) == [] and stack.databroker_vss(in_dir) == "/in/vss-databroker.json,/in/drive-state.json"
    env.setenv(stack.APP_SIGNALS_ENV, "overspeed-warning")
    assert stack.stage_app_signals(in_dir) == ["overspeed-warning"]
    assert (in_dir / "app-overspeed-warning.vss.json").read_bytes() == (APP / "appstate.vss.json").read_bytes()
    assert stack.databroker_vss(in_dir) == "/in/vss-databroker.json,/in/drive-state.json,/in/app-overspeed-warning.vss.json"


@pytest.mark.parametrize("value", ["", "overspeed-warning,", "overspeed-warning,overspeed-warning", "../apps", "Overspeed",
                                   "a b", "overspeed-warning\n", "hard-brake-hazard", "no-such-app"])
def test_the_stack_refuses_a_bad_or_unknown_app_name(staged, value):
    stack, in_dir, env = staged
    env.setenv(stack.APP_SIGNALS_ENV, value)
    with pytest.raises(stack.StackError):
        stack.stage_app_signals(in_dir)
    assert not list(in_dir.glob("app-*"))


def test_the_stack_refuses_an_app_file_that_names_a_signal_already_there(staged):
    stack, in_dir, env = staged
    (in_dir / stack.SIGSIM_CATALOGUE).write_bytes((APP / "appstate.vss.json").read_bytes())
    env.setenv(stack.APP_SIGNALS_ENV, "overspeed-warning")
    with pytest.raises(stack.StackError, match="redefines"):
        stack.stage_app_signals(in_dir)
    assert not list(in_dir.glob("app-*"))


def test_the_two_configs_differ_in_version_and_limit_only():
    one, two = (json.loads((APP / n).read_text(encoding="utf-8")) for n in ("config.json", "config-1.1.0.json"))
    assert one == {"app": "overspeed-warning", "app_version": "1.0.0", "limit_kmh": 50, "margin_kmh": 3}
    assert two == dict(one, app_version="1.1.0", limit_kmh=30)


def test_the_dockerfile_adds_the_binary_and_the_config_to_the_pinned_base_and_runs_as_no_root():
    text = (APP / "Dockerfile").read_text(encoding="utf-8")
    base = re.findall(r"^FROM (\S+)$", text, re.M)
    assert base == re.findall(r"^FROM (\S+)$", (REPO / "sdv/cpp/bridge/Dockerfile").read_text(encoding="utf-8"), re.M)
    assert "@sha256:" in base[0] and "\nUSER 10001:10001\n" in text
    assert not re.search(r"^RUN ", text, re.M)
    assert re.findall(r"^COPY (.+)$", text, re.M) == ["sdv-overspeed-warning /app/bin/sdv-overspeed-warning",
                                                      "config.json /app/config.json"]


def test_the_sources_name_no_monitor_signal_and_no_actuation():
    src = "".join(p.read_text(encoding="utf-8") for p in PKG.glob("*.?pp"))
    code = re.sub(r"//[^\n]*", "", src)
    assert "Monitor" not in code and "Hazard.IsSignaling" not in code and "actuate(" not in code.lower()


# --- the refused starts ---------------------------------------------------------------------------------------------------

GOOD = {"app": "overspeed-warning", "app_version": "1.0.0", "limit_kmh": 50, "margin_kmh": 3}


@pytest.mark.parametrize("config, env, word", [
    (dict(GOOD, app="other"), {}, "app is not this app"),
    (dict(GOOD, app_version="01.0.0"), {}, "app_version"),
    (dict(GOOD, app_version="1.0"), {}, "app_version"),
    (dict(GOOD, app_version="1.0" + ".0" * 2), {}, "app_version"),
    (dict(GOOD, limit_kmh=4), {}, "limit_kmh"),
    (dict(GOOD, limit_kmh=251), {}, "limit_kmh"),
    (dict(GOOD, limit_kmh=50.0), {}, "limit_kmh"),
    (dict(GOOD, limit_kmh=True), {}, "limit_kmh"),
    (dict(GOOD, margin_kmh=-1), {}, "margin_kmh"),
    (dict(GOOD, margin_kmh=21), {}, "margin_kmh"),
    (dict(GOOD, extra=1), {}, "four fields"),
    ([1], {}, "four fields"),
    (None, {}, "cannot be read"),
    (GOOD, {"APP_IMAGE_ID": ""}, "APP_IMAGE_ID"),
    (GOOD, {"APP_IMAGE_ID": "sha256:" + "AB" * 32}, "APP_IMAGE_ID"),
    (GOOD, {"KUKSA_ADDRESS": "192.0.2.1:55555"}, "KUKSA_ADDRESS"),
    (GOOD, {"KUKSA_ADDRESS": "localhost:55555"}, "KUKSA_ADDRESS"),
    (GOOD, {"KUKSA_ADDRESS": "127.0.0.1:65536"}, "KUKSA_ADDRESS"),
    (GOOD, {"KUKSA_ADDRESS": "127.0.0.1"}, "KUKSA_ADDRESS"),
])
def test_a_bad_config_or_environment_is_refused_and_names_no_value(cpp, tmp_path, config, env, word):
    path = tmp_path / "config.json"
    if config is not None:
        path.write_text(json.dumps(config), encoding="utf-8")
    full = dict(cs.ENV, APP_IMAGE_ID=IMAGE_ID, HBH_LOG=str(tmp_path / "log"), SDV_OVERSPEED_TEST_CONFIG=str(path))
    a, b = socket.socketpair()                          # the -test variant asks for its clock only once it has started
    try:
        full["SDVCPP_CLOCK_FD"] = str(b.fileno())
        r = subprocess.run([str(cpp["test"])], capture_output=True, text=True, timeout=60, env=dict(full, **env),
                           pass_fds=(b.fileno(),))
    finally:
        a.close()
        b.close()
    assert r.returncode == 2 and word in r.stderr and r.stdout == "", r
    assert "192.0.2.1" not in r.stderr


def test_the_deployed_binary_takes_no_config_path_and_no_argument(cpp, tmp_path):
    assert b"SDVCPP_CLOCK_FD" not in cpp["real"].read_bytes()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(GOOD), encoding="utf-8")
    r = subprocess.run([str(cpp["real"])], capture_output=True, text=True, timeout=60,
                       env=dict(cs.ENV, APP_IMAGE_ID=IMAGE_ID, SDV_OVERSPEED_TEST_CONFIG=str(path)))
    assert r.returncode == 2 and "the config file cannot be read" in r.stderr
    assert subprocess.run([str(cpp["real"]), "run"], capture_output=True, timeout=60, env=cs.ENV).returncode == 2


# --- the run, one step at a time ------------------------------------------------------------------------------------------

class Stepper(cs.Sim):
    """test_sdv_carstate's parked process, for any -test binary: argv and environment are the caller's."""

    STEP_NS = 100 * MS

    def __init__(self, argv, broker, env, tmp_path):                                                         # noqa: F811
        super().__init__(None, broker, None, tmp_path=tmp_path)
        self.argv, self.extra_env = argv, env

    def next_wall(self, extra=0):
        return self.wall + (self.STEP_NS + extra if self.started else 0)

    def start(self, wait=True):
        a, b = socket.socketpair()
        with open(self.err, "wb") as errf:
            self.proc = subprocess.Popen(self.argv, stdout=subprocess.PIPE, stderr=errf, pass_fds=(b.fileno(),), bufsize=0,
                                         env=dict(cs.ENV, SDVCPP_CLOCK_FD=str(b.fileno()), **self.extra_env))
        b.close()
        self.sock = a
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        self.wait_parked()
        self.started = True


class Run:
    def __init__(self, cpp, broker, tmp_path, **config):                                                     # noqa: F811
        path = tmp_path / "config.json"
        path.write_text(json.dumps(dict(GOOD, **config)), encoding="utf-8")
        self.b = broker
        self.log = tmp_path / "app.jsonl"
        self.sim = Stepper([str(cpp["test"])], broker, {
            "APP_IMAGE_ID": IMAGE_ID, "KUKSA_ADDRESS": broker.target, "HBH_LOG": str(self.log),
            "SDV_OVERSPEED_TEST_CONFIG": str(path)}, tmp_path)
        self.leaves = {}

    def speed(self, kmh, age_ms=0):
        self.b.set("Vehicle.Speed", kmh, self.sim.next_wall() - age_ms * MS)

    def take(self, published):
        for rec in published:
            self.leaves[rec["path"]] = rec["value"]
        return published

    def step(self, kmh=None, n=1):
        """n steps, each on a fresh speed (None: the databroker keeps what it had); the warning after them."""
        for _ in range(n):
            if kmh is not None:
                self.speed(kmh)
            self.take(self.sim.step())
        return self.leaves.get(WARNING)

    def start(self, kmh):
        if kmh is not None:
            self.speed(kmh)
        self.sim.start()
        self.take(self.b.new())


@pytest.fixture
def run(cpp, broker, tmp_path):                                                                              # noqa: F811
    r = Run(cpp, broker, tmp_path)
    yield r
    if r.sim.proc is not None and r.sim.proc.poll() is None:
        r.sim.kill()


def test_the_warning_needs_the_speed_above_limit_and_margin_for_the_hold_and_ends_at_the_limit(run):
    run.start(40.0)
    assert run.leaves[WARNING] is False and run.leaves[LIMIT] == 50
    assert run.step(53.0, 20) is False                  # not above limit + margin
    assert run.step(53.5, 5) is False                   # 400 ms after the first read above
    assert run.step(52.0) is False                      # a break: the hold starts again
    assert run.step(53.5, 5) is False
    assert run.step(53.5) is True                       # 500 ms
    assert run.step(50.5, 20) is True                   # between the limit and the margin: stays
    assert run.step(50.0) is False                      # at the limit: at once


def test_the_log_holds_faults_and_no_case_of_speeding(run):
    """Regulation (EU) 2021/1958, Annex I, 2.4.2: a drive above the limit leaves the log a drive below it leaves."""
    run.start(40.0)
    assert run.step(80.0, 10) is True and run.step(40.0, 5) is False and run.step(80.0, 10) is True
    assert [e["event"] for e in run.sim.events] == ["start", "state"]
    run.b.unset("Vehicle.Speed")
    run.step(None, 2)
    assert run.sim.stop(signal.SIGTERM) == 0
    logged = [json.loads(ln) for ln in run.log.read_text(encoding="utf-8").splitlines()]
    assert [(e["event"], e.get("state")) for e in logged] == [
        ("start", None), ("state", "running"), ("state", "degraded"), ("state", "stopping"), ("stop", None)]
    for e in logged:
        assert set(e) <= {"event", "t", "t_wall", "state", "app", "app_version", "limit_kmh", "margin_kmh"}


def test_a_stale_missing_or_impossible_speed_ends_the_warning_and_the_app_says_degraded(run):
    run.start(80.0)
    assert run.step(80.0, 10) is True and run.leaves[BRANCH + ".State"] == "running"
    assert run.step(None, 5) is True                    # the last stamp is 500 ms old: still fresh
    assert run.step(None) is False
    run.step(None, 10)
    assert run.leaves[BRANCH + ".State"] == "degraded"
    assert run.step(80.0, 20) is True and run.leaves[BRANCH + ".State"] == "running"
    assert run.step(-1.0) is False
    assert run.step(80.0, 10) is True
    run.b.unset("Vehicle.Speed")
    assert run.step(None) is False


def test_a_degraded_app_says_so_before_its_off_and_does_not_repeat_it(run):
    run.start(80.0)
    assert run.step(80.0, 10) is True
    run.b.unset("Vehicle.Speed")
    lost = [(r["path"], r["value"]) for r in run.take(run.sim.step())]
    assert lost.index((BRANCH + ".State", "degraded")) < lost.index((WARNING, False))
    later = [r["path"] for _ in range(30) for r in run.take(run.sim.step())]
    assert later.count(BRANCH + ".Seq") == 3 and WARNING not in later
    back = [r["path"] for r in (run.speed(40.0), run.take(run.sim.step()))[1]]
    assert WARNING in back and run.leaves[BRANCH + ".State"] == "running"


def test_the_heartbeat_counts_and_the_stop_publishes_no_warning(run):
    run.start(80.0)
    first = dict(run.leaves)
    assert first[BRANCH + ".Seq"] == 1 and first[BRANCH + ".ImageId"] == IMAGE_ID
    assert first[BRANCH + ".App"] == "overspeed-warning" and first[BRANCH + ".AppVersion"] == "1.0.0"
    assert first[BRANCH + ".IsHazardRequested"] is False and first[BRANCH + ".ActuateResult"] == "none"
    assert run.step(80.0, 30) is True and run.leaves[BRANCH + ".Seq"] == 4
    kinds = {r["path"]: r["kind"] for r in run.b.published()}
    assert {kinds[p] for p in (LIMIT, BRANCH + ".Seq", BRANCH + ".SchemaVersion")} == {"uint32"}
    assert run.sim.stop(signal.SIGTERM) == 0
    run.take(run.b.new())
    assert run.leaves[WARNING] is False and run.leaves[BRANCH + ".State"] == "stopping" and run.leaves[BRANCH + ".Seq"] == 5
    logged = [json.loads(ln) for ln in run.log.read_text(encoding="utf-8").splitlines()]
    assert logged == run.sim.events and logged[0]["event"] == "start" and logged[-1]["event"] == "stop"


def test_a_databroker_that_goes_away_is_said_once_and_taken_again(run):
    run.start(80.0)
    run.step(80.0, 10)
    run.b.down(True)
    run.step(80.0, 15)
    run.b.down(False)
    assert run.step(80.0, 10) is True
    assert [e["state"] for e in run.sim.named("databroker")] == ["lost", "back"]


def test_ota_lites_health_check_passes_on_a_running_app_and_not_on_another_version(run):
    health = load_health()
    run.start(40.0)

    class Source:
        def read(self, paths):
            return {p: run.leaves.get(p) for p in paths}

    def check(version):
        t = [0.0]

        def sleep(s):
            t[0] += s
            run.step(40.0, max(1, round(s * 10)))
        return health.check(Source(), "overspeed-warning", version, IMAGE_ID, lambda: "running", lambda: t[0], sleep)

    ok, why, beats = check("1.0.0")
    assert ok and beats >= health.BEATS, why
    assert not check("1.1.0")[0]


def test_without_the_apps_signals_the_health_check_ends_at_its_deadline_and_refuses():
    """A databroker that lacks the leaves makes every read raise: the check gives up at its bound, so the updater rolls back."""
    health = load_health()
    t = [0.0]

    class Source:
        def read(self, paths):
            raise RuntimeError("not found")

    ok, why, beats = health.check(Source(), "overspeed-warning", "1.0.0", IMAGE_ID, lambda: "running", lambda: t[0],
                                  lambda s: t.__setitem__(0, t[0] + s))
    assert (ok, beats) == (False, 0) and "unreadable reads" in why
    assert health.DEADLINE_S <= t[0] <= health.DEADLINE_S + health.POLL_S
