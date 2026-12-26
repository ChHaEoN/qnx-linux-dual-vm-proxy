"""The QM feed's live sender (sdv/scenenode), the rclcpp node over scene_core, and the drive state's node,
in the image sdv/stack/images.json's scenenode entry pins.

scene_core's rules have their own tests (tests/test_sdv_scene.py). Here is what the node adds: which topics it asks for and
how, which field of a message goes where, the arrival, the threads, the sockets and the end. Each run has a network
namespace of its own (a holder container on --network none, the others joined to it), so DDS (sdv/aw/ros-env.json's
single-host XML) and port 7194 reach nothing but that run's containers, each under the stack's flags. The other side is
sdv/scenenode/scenepeer.py in a container of the same image: it publishes made-up messages and takes the datagrams. Every
datagram of every run goes through the cluster's C decoder (cl_qm.c), which must take it and read what clqm.py reads.

NOTHING IS JUDGED BY A TIME. A test waits for a thing to happen and fails only when it has not within BOUND_S, a bound far
past any busy PC. An age is held to the datagram's own monotonic clock: the arrival the two give must be one and the same in
each datagram until a new message comes, however late the datagrams are. How many ticks a busy PC misses is never read.

THE DRIVE STATE'S NODE. Its lines, read by the program they are for (sdv/cpp/drivestate's drive_vectors, when it is built): the
states a late node finds, each change, a silence of the heartbeat, which it answers by asking for the two states anew, and
Autoware's own heartbeat, operation mode and fail-safe nodes, started from the pinned image.

WHEN IT RUNS. In WSL, when Docker answers, gcc is there and the pinned image is in the store with this tree's sources;
otherwise those tests skip with the reason. SCENENODE_REQUIRED=1 turns a skip into a failure. Hosted CI has no image.
SCENENODE_COMPILED=amd64 or arm64 runs the same tests on this tree's nodes, compiled in that architecture's Autoware base and mounted
into containers of the base (build_image.py compile): no image is needed. arm64 runs under emulation on a PC.

What this does NOT show: any timing; a run of Autoware (the pinned image's own publishers are started for their QoS and
publish nothing the node would show); the order of the latched two where the wall clock was set back between them; that the
50 ms hold while a huge message is read, since a test cannot tell that from a busy PC; anything on the Orin.
"""
import ctypes
import hashlib
import importlib.util
import itertools
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
PKG = REPO / "sdv" / "scenenode"
CLUSTER = REPO / "sdv" / "cluster"
NODE_CPP = PKG / "src" / "sdv_scene_node.cpp"
IMAGES = json.loads((REPO / "sdv" / "stack" / "images.json").read_text(encoding="utf-8"))
ROS = json.loads((REPO / "sdv" / "aw" / "ros-env.json").read_text(encoding="utf-8"))
REQUIRED = os.environ.get("SCENENODE_REQUIRED") == "1"
COMPILED = os.environ.get("SCENENODE_COMPILED")
CACHE = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser() / "scenenode"
LABEL, TOKEN = "sdv.scenenode.test", uuid.uuid4().hex
NODE, PEER_IN, RUN_IN = "sdv_scene_node", "/sdv-peer/scenepeer.py", "/sdv-run"
NODE_IN = "/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/sdv_scene_node"
DRIVE_NODE, DRIVE_IN = "sdv_drive_node", "/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/sdv_drive_node"
BOUND_S = 300                              # design: how long a thing may take to happen before it counts as not happening
BIND, TO, TO2 = "127.0.0.1", "127.0.0.2", "127.0.0.3"                  # in the run's own namespace
LOGS = ("--tmpfs", "/tmp:uid=1000", "-e", "ROS_LOG_DIR=/tmp")            # the node is given no place for a log
SHA = re.compile(r"sha256:[0-9a-f]{64}")
SET, ARRIVED = 2, 3
# kind: (topic, type, latched)
TOPICS = {"pose": ("/localization/kinematic_state", "nav_msgs/msg/Odometry", False),
          "route": ("/planning/mission_planning/route", "autoware_planning_msgs/msg/LaneletRoute", True),
          "route_state": ("/api/routing/state", "autoware_adapi_v1_msgs/msg/RouteState", True),
          "remaining": ("/planning/mission_remaining_distance_time", "autoware_internal_msgs/msg/MissionRemainingDistanceTime", False),
          "path": ("/planning/trajectory", "autoware_planning_msgs/msg/Trajectory", False),
          "objects": ("/perception/object_recognition/detection/objects", "autoware_perception_msgs/msg/DetectedObjects", False),
          "clock": ("/clock", "rosgraph_msgs/msg/Clock", False)}

# kind: (topic, type, reliability, durability), as Autoware offers them and the drive state's node asks for them
DRIVE_TOPICS = {"heartbeat": ("/api/system/heartbeat", "autoware_adapi_v1_msgs/msg/Heartbeat", "BEST_EFFORT", "VOLATILE"),
                "mode": ("/api/operation_mode/state", "autoware_adapi_v1_msgs/msg/OperationModeState", "RELIABLE", "TRANSIENT_LOCAL"),
                "mrm": ("/api/fail_safe/mrm_state", "autoware_adapi_v1_msgs/msg/MrmState", "RELIABLE", "TRANSIENT_LOCAL"),
                "control": ("/vehicle/status/control_mode", "autoware_vehicle_msgs/msg/ControlModeReport", "RELIABLE", "VOLATILE")}
ADAPI_KINDS = ("heartbeat", "mode", "mrm")               # the vehicle's interface is no node of Autoware's

_saved = sys.dont_write_bytecode
sys.dont_write_bytecode = True
if str(CLUSTER) not in sys.path:
    sys.path.insert(0, str(CLUSTER))
import clmap  # noqa: E402
import clqm  # noqa: E402

sys.dont_write_bytecode = _saved


@pytest.fixture(scope="module")
def bi():
    spec = importlib.util.spec_from_file_location("_sdv_scenenode_build_image", str(PKG / "build_image.py"))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    saved = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = saved
    return mod


# ============================================================ everywhere: the files

def test_the_sources_digest_names_the_package_the_core_and_the_entrypoint(bi):
    own = {"sdv/scenenode/" + n for n in ("Dockerfile", "CMakeLists.txt", "package.xml", "src/sdv_backup_node.cpp", "src/sdv_drive_node.cpp",
                                       "src/sdv_scene_node.cpp")}
    rels = list(bi.project_sources())
    assert rels == sorted(rels) and own < set(rels)
    assert {"sdv/aw/aw-entrypoint.sh", "sdv/cpp/scene/scene_core.cpp", "sdv/cpp/scene/scene_core.hpp",
            "sdv/cpp/drivestate/drive_core.hpp", "sdv/cpp/clbackup/clbackup_core.cpp"} < set(rels)
    lines = "".join("%s  %s\n" % (hashlib.sha256((REPO / r).read_bytes()).hexdigest(), r) for r in rels)
    assert bi.sources_sha256() == hashlib.sha256(lines.encode("utf-8")).hexdigest()
    # what CMake compiles is what is staged, and the package holds no file that is neither staged nor named here
    built = set(re.findall(r"\b((?:src|cpp)/\S+\.cpp)\b", (PKG / "CMakeLists.txt").read_text(encoding="utf-8")))
    assert {"src/sdv_scenenode/" + s for s in built} == {p for p in bi.project_sources().values() if p.endswith(".cpp")}
    assert sorted(p.relative_to(PKG).as_posix() for p in PKG.rglob("*") if p.is_file()) == sorted(
        [r[len("sdv/scenenode/"):] for r in own] + ["README.md", "build_image.py", "ros-node-start.sh", "scenepeer.py"])


def test_the_dockerfile_is_from_the_pinned_amd64_member_and_names_no_other_image(bi, monkeypatch, tmp_path):
    bi.check_dockerfile(IMAGES)
    text = (PKG / "Dockerfile").read_text(encoding="utf-8")
    for wrong in (text.replace("968047ad", "00000000"), text + "COPY --from=busybox /x /x\n", text + "FROM busybox\n"):
        (tmp_path / "Dockerfile").write_text(wrong, encoding="utf-8")
        monkeypatch.setattr(bi, "DOCKERFILE", tmp_path / "Dockerfile")
        with pytest.raises(bi.BuildError):
            bi.check_dockerfile(IMAGES)


def test_an_images_config_is_refused_unless_it_is_this_trees(bi):
    want = {k: "x" for k in bi.LABEL_KEYS}
    good = {"Labels": dict(want, other="y"), "Entrypoint": ["/sdv-aw/aw-entrypoint.sh"], "User": "aw"}
    bi.check_config(good, want)
    unset = dict(want, **{bi.LABEL_KEYS[2]: "unset"})
    for cfg, w in ((dict(good, User="root"), want), (dict(good, Entrypoint=None), want), (dict(good, Labels=None), want),
                   (dict(good, Labels=dict(want, **{bi.LABEL_KEYS[1]: "z"})), want), (dict(good, Labels=unset), unset)):
        with pytest.raises(bi.BuildError):
            bi.check_config(cfg, w)


@pytest.mark.parametrize("arch", ["amd64", "arm64"])
def test_a_pin_reads_the_image_as_the_architecture_asked_for(bi, monkeypatch, arch):
    iid, saver, asked = "sha256:" + "a" * 64, bi._by_file("sdv/rosvss/build_image.py"), []
    values = (IMAGES["autoware2"][arch]["manifest_digest"], bi.sources_sha256(), "g++", "3", "0")
    cfg = {"config": {"Labels": dict(zip(bi.LABEL_KEYS, values)), "Entrypoint": ["/sdv-aw/aw-entrypoint.sh"], "User": "aw"}}

    def saved_config(image, of):
        asked.append((image, of))
        if of != arch:
            raise saver.BuildError("another architecture")
        return "sha256:" + "c" * 64, cfg
    monkeypatch.setattr(saver, "saved_config", saved_config)
    got = bi.pin(iid, arch)
    assert asked == [(iid, arch)] and got[arch] == {"id": iid, "config_digest": "sha256:" + "c" * 64, "tag": bi.tag_of(arch, bi.DEFAULT_TAG)}
    with pytest.raises(bi.BuildError, match="another architecture"):
        bi.pin(iid, "arm64" if arch == "amd64" else "amd64")


def test_the_images_json_entry_pins_an_image_of_this_tree_by_id_and_the_stack_never_names_it(bi):
    e = IMAGES["scenenode"]
    assert list(e) == ["about", "amd64", "arm64", "labels"] and list(e["amd64"]) == ["id", "config_digest", "tag"]
    arm = e["arm64"]
    assert list(arm) == [*e["amd64"], "labels"] and SHA.fullmatch(arm["id"]) and arm["tag"] == bi.DEFAULT_TAG + "-arm64"
    assert arm["labels"] == {**e["labels"], "sdv.scenenode.base_digest": IMAGES["autoware2"]["arm64"]["manifest_digest"]}
    pin, keys = e["amd64"], list(IMAGES)
    assert SHA.fullmatch(pin["id"]) and SHA.fullmatch(pin["config_digest"]) and pin["id"] != pin["config_digest"]
    assert pin["tag"] == bi.DEFAULT_TAG and list(e["labels"]) == list(bi.LABEL_KEYS)
    assert e["labels"]["sdv.scenenode.base_digest"] == IMAGES["autoware2"]["amd64"]["manifest_digest"]
    assert e["labels"]["sdv.scenenode.sources_sha256"] == bi.sources_sha256(), "a changed staged source needs a rebuild and a re-pin"
    assert bi.NODES_IN_IMAGE == {n: NODE_IN[:-len(NODE)] + n for n in (NODE, DRIVE_NODE, "sdv_backup_node")}
    assert keys.index("autoware2") < keys.index("scenenode") < keys.index("zenoh")
    for words in ("amd64 and arm64", "by this ID only", "the stack never starts it"):
        assert words in e["about"], words
    for f in [REPO / "sdv" / "stack" / n for n in ("stack.py", "bundle.py", "step3.py")] + [REPO / "sdv" / "arm64" / "arm64.py"]:
        assert "scenenode" not in f.read_text(encoding="utf-8"), f


def test_the_command_line_and_the_sockets_are_the_replays():
    """The two senders hold a copy each of the same parts, the one in sdv/cpp/scene being pinned: they must not part."""
    ours = NODE_CPP.read_text(encoding="utf-8")
    theirs = (REPO / "sdv" / "cpp" / "scene" / "sdv_scene_send.cpp").read_text(encoding="utf-8")
    for start in ("std::string read_file(", "std::optional<int> small_decimal(", "std::uint32_t address_of(", "struct Destination {"):
        blocks = [t[t.index("\n" + start):] for t in (ours, theirs)]
        blocks = [b[:b.index("\n}", 1)] for b in blocks]
        assert blocks[0] == blocks[1] and len(blocks[0]) > 100, start
    for text in (ours, theirs):
        assert "constexpr std::uint16_t PORT = 7194;" in text


def test_the_files_are_lf_and_ascii_and_the_readme_says_what_is_open():
    for p in [p for p in PKG.rglob("*") if p.is_file()] + [Path(__file__)]:
        raw = p.read_bytes()
        assert b"\r" not in raw and all(b < 0x80 for b in raw), p
    text = " ".join((PKG / "README.md").read_text(encoding="utf-8").split())
    assert text.lower().count("does not demonstrate") == 1
    for words in ("arm64 one", "tests/test_sdv_scenenode.py", "ARRIVED", "pins an image of each architecture", "BEST_EFFORT", "TRANSIENT_LOCAL",
                  "orientation_availability", DRIVE_NODE):
        assert words in text, words


# ============================================================ the runs

def skip_or_fail(why):
    if REQUIRED:
        pytest.fail("SCENENODE_REQUIRED=1, so this does not skip: " + why)
    pytest.skip(why)


def docker(*args, timeout=BOUND_S, check=True):
    p = subprocess.run(["docker", *[str(a) for a in args]], capture_output=True, text=True, timeout=timeout)
    if check and p.returncode != 0:
        raise AssertionError("docker %s: exit %d: %s" % (args[0], p.returncode, (p.stderr or p.stdout)[-2000:]))
    return p


def image():
    if COMPILED:
        return "%s@%s" % (IMAGES["autoware2"]["repo"], IMAGES["autoware2"][COMPILED]["manifest_digest"])
    return IMAGES["scenenode"]["amd64"]["id"]


def nodes_of(bi):
    """Where this tree's compiled nodes are, by their sources digest."""
    return CACHE / str(COMPILED) / bi.sources_sha256()


def gate_why(bi):
    if not sys.platform.startswith("linux"):
        return "the node's runs are in WSL Ubuntu-24.04 only"
    if shutil.which("docker") is None or shutil.which("gcc") is None:
        return "no docker CLI or no gcc"
    if docker("version", "--format", "{{.Server.Version}}", check=False).returncode != 0:
        return "Docker does not answer"
    if COMPILED:
        base = bi._base()
        try:
            base.check_base(base.load_images(), COMPILED)
        except base.BuildError as exc:
            return str(exc)
        if not (nodes_of(bi) / "lib").is_dir():
            bi.compile_only(COMPILED, nodes_of(bi))
        Run.compiled = ["-v", "%s:%s:ro" % (nodes_of(bi) / "lib", os.path.dirname(NODE_IN))]
        return ""
    p = docker("image", "inspect", "--format", "{{json .Config.Labels}}", image(), check=False)
    if p.returncode != 0:
        return "the pinned image is not in the store: build it with sdv/scenenode/build_image.py build"
    labels = json.loads(p.stdout) or {}
    if any(labels.get(k) != v for k, v in IMAGES["scenenode"]["labels"].items()):
        return "the pinned image carries other labels than images.json's scenenode entry"
    if labels["sdv.scenenode.sources_sha256"] != bi.sources_sha256():
        return "the pinned image was built from other sources than this tree's: rebuild and re-pin"
    return ""


DECODER_C = r"""
#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "cl_qm.h"
int main(void)
{
	static char line[8192];
	while (fgets(line, sizeof line, stdin)) {
		size_t n = strcspn(line, "\n") / 2, i;
		unsigned char *p = malloc(n ? n : 1);
		cl_qm q;
		int r;
		for (i = 0; i < n; i++) {
			unsigned v;
			sscanf(line + 2 * i, "%2x", &v);
			p[i] = (unsigned char)v;
		}
		memset(&q, 0, sizeof q);
		r = cl_qm_decode(p, n, &q);
		free(p);
		if (r) {
			printf("drop\t%d\n", r);
			continue;
		}
		printf("ok\t%04x\t%u\t%016" PRIx64 "\t%016" PRIx64 "\t%08lx\t%08lx\t%ld\t%ld\t%u\t%d\t%d\t%u\t%lu\t%lu\t%lu\t%u\t%u\t%u\t%u\t",
			(unsigned)q.flags, (unsigned)q.nsections, q.seq, q.mono_ns, (unsigned long)q.map_id, (unsigned long)q.route_id,
			(long)q.x_cm, (long)q.y_cm, (unsigned)q.heading_cdeg, (int)q.speed_cms, (int)q.yaw_mrads, (unsigned)q.pose_age_ms,
			(unsigned long)q.turn_dist_dm, (unsigned long)q.remain_dm, (unsigned long)q.remain_s, (unsigned)q.arrival_min,
			(unsigned)q.remain_age_ms, (unsigned)q.turn, (unsigned)q.limit_kmh);
		for (i = 0; i < q.street_len; i++)
			printf("%02x", (unsigned)q.street[i]);
		printf("%s\t%d\t%u\t", q.street_len ? "" : "-", (int)q.has_path, (unsigned)q.path_age_ms);
		for (i = 0; i < q.path_count; i++)
			printf("%s%d:%d", i ? "," : "", (int)q.path_x_cm[i], (int)q.path_y_cm[i]);
		printf("%s\t%d\t%u\t", q.path_count ? "" : "-", (int)q.has_objects, (unsigned)q.obj_age_ms);
		for (i = 0; i < q.obj_count; i++)
			printf("%s%u:%d:%d:%u:%u:%u:%u", i ? "," : "", (unsigned)q.obj[i].cls, (int)q.obj[i].x_cm, (int)q.obj[i].y_cm,
				(unsigned)q.obj[i].heading_cdeg, (unsigned)q.obj[i].length_dm, (unsigned)q.obj[i].width_dm,
				(unsigned)q.obj[i].height_dm);
		printf("%s\n", q.obj_count ? "" : "-");
	}
	return 0;
}
"""


@pytest.fixture(scope="module")
def decoder(bi, tmp_path_factory):
    """The C decoder; and the module's gate: without an image to run, no run starts."""
    why = gate_why(bi)
    if why:
        skip_or_fail(why)
    d = tmp_path_factory.mktemp("decoder")
    (d / "decode.c").write_text(DECODER_C, encoding="ascii")
    subprocess.run(["gcc", "-std=c99", "-Wall", "-Wextra", "-Werror", "-I", str(CLUSTER), "-o", str(d / "decode"), str(d / "decode.c"),
                    *(str(CLUSTER / n) for n in ("cl_qm.c", "cl_step.c", "cl_feed.c")), "-lm"], check=True, timeout=BOUND_S)
    yield d / "decode"
    left = docker("ps", "-aq", "--filter", "label=%s=%s" % (LABEL, TOKEN), check=False).stdout.split()
    if left:
        docker("rm", "-f", "-v", *left, check=False)


class Peer:
    """A container of scenepeer.py, the commands to it and its answers."""

    def __init__(self, run, name):
        self.run, self.name, self.answers, self.ended = run, name, [], False
        self.err = run.root / (name + ".err")
        with open(self.err, "wb") as err:
            self.proc = subprocess.Popen(["docker"] + run.argv(["python3", "-B", PEER_IN], name, "-i", *LOGS), stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=err)
        threading.Thread(target=self._read, daemon=True).start()
        self._answer(1, "start")

    def _read(self):
        for raw in self.proc.stdout:
            rec = json.loads(raw)
            with self.run.changed:
                if "hex" in rec:
                    buf = bytes.fromhex(rec["hex"])
                    self.run.raw.append((rec["at"], buf))
                    self.run.got[rec["at"]].append(clqm.decode(buf))
                else:
                    self.answers.append(rec)
                self.run.changed.notify_all()
        with self.run.changed:
            self.ended = True
            self.run.changed.notify_all()

    def _answer(self, n, op):
        with self.run.changed:
            self.run.changed.wait_for(lambda: len(self.answers) >= n or self.ended, 2 * BOUND_S)
            assert len(self.answers) >= n, "%s gave no answer to %s: %s" % (self.name, op, self.err.read_text()[-2000:])
            assert self.answers[n - 1]["done"] == op
            return self.answers[n - 1]

    def ask(self, op, **kw):
        n = len(self.answers) + 1
        self.proc.stdin.write((json.dumps(dict(kw, op=op)) + "\n").encode("ascii"))
        self.proc.stdin.flush()
        return self._answer(n, op)

    def publish(self, line, every=None):
        self.ask("publish", line=line, **({} if every is None else {"every": every}))

    def delivered(self, kind):
        assert self.ask("delivered", type=kind, within=BOUND_S)["delivered"], "the node never took the %s" % kind


class Run:
    """One run: the main peer, whose namespace every other container joins, and the node. close() removes them all."""

    compiled: list = []                         # SCENENODE_COMPILED's mount

    def __init__(self, root, decoder):
        self.root, self.decoder, self.rid, self.holder = Path(root), decoder, uuid.uuid4().hex[:16], None
        self.changed, self.got, self.raw = threading.Condition(), {TO: [], TO2: []}, []
        (self.root / "cyclonedds.xml").write_text(ROS["cyclonedds_single_host"], encoding="utf-8")
        (self.root / "map.osm").write_bytes(MAP_FILE)
        (self.root / "pack.qcm").write_bytes(make_pack(TOWN))

    def open(self):
        self.peer = Peer(self, "peer")
        self.holder = self.name("peer")

    def name(self, what):
        return "sdv-scenenode-%s-%s" % (self.rid, what)

    def argv(self, cmd, what, *how):
        return ["run", *how, "--name", self.name(what), "--pull", "never", "--platform", "linux/" + (COMPILED or "amd64"),
                "--label", "%s=%s" % (LABEL, TOKEN),
                "--label", "%s.run=%s" % (LABEL, self.rid), "--network", "container:" + self.holder if self.holder else "none",
                "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "aw", "--memory", "2g",
                "--memory-swap", "2g", "--entrypoint", "/sdv-aw/aw-entrypoint.sh", "-v", "%s:/sdv-aw:ro" % (REPO / "sdv" / "aw"),
                "-v", "%s:%s:ro" % (PKG / "scenepeer.py", PEER_IN), "-v", "%s:%s:ro" % (self.root, RUN_IN), *self.compiled,
                "-e", "ROS_DOMAIN_ID=%d" % ROS["ros_domain_id"], "-e", "RMW_IMPLEMENTATION=" + ROS["rmw"],
                "-e", "CYCLONEDDS_URI=file://%s/cyclonedds.xml" % RUN_IN, image()] + [str(c) for c in cmd]

    def start(self, *extra, listen=(TO,)):
        """The node, its datagrams taken from the first on at the addresses listened to."""
        for a in listen:
            self.peer.ask("listen", address=a)
        docker(*self.argv([NODE_IN, "--map-file", RUN_IN + "/map.osm", "--pack", RUN_IN + "/pack.qcm", "--bind", BIND, "--to", TO,
                           "--utc-offset-min", "60", *extra], "node", "-d"))

    def await_(self, what, pred, at=TO, since=0):
        """The first datagram taken at `at`, from the since-th on, that pred holds for; and its index."""
        seen = since

        def found():
            nonlocal seen
            while seen < len(self.got[at]) and not pred(self.got[at][seen]):
                seen += 1
            return seen < len(self.got[at])
        with self.changed:
            end = time.monotonic() + BOUND_S
            while not self.changed.wait_for(found, 5):
                running = docker("inspect", "-f", "{{.State.Running}}", self.name("node"), check=False).stdout.strip()
                if running != "true" or time.monotonic() > end:
                    lg = docker("logs", self.name("node"), check=False)
                    raise AssertionError("%s: not in %d datagrams (the node running: %s)\nthe last: %s\n%s" % (
                        what, len(self.got[at]), running, self.got[at][-1:], (lg.stdout + lg.stderr)[-2000:]))
            return self.got[at][seen], seen

    def now(self, at=TO):
        with self.changed:
            return len(self.got[at])

    def more(self, n, at=TO):
        """Wait for n further datagrams; the index after them."""
        return self.await_("%d more datagrams" % n, lambda _q: True, at, since=self.now(at) + n - 1)[1] + 1

    def stop(self, how=("stop", "-t", str(BOUND_S))):
        """The node ended by a signal: its counts. Its exit status must be 0 and its one line the form's."""
        docker(*how, self.name("node"), timeout=2 * BOUND_S)
        code = int(docker("wait", self.name("node"), timeout=2 * BOUND_S).stdout)
        lg = docker("logs", self.name("node"))
        m = re.fullmatch(r"sdv_scene_node: datagrams (\d+), --to sent (\d+) failed (\d+)(?:, --to2 sent (\d+) failed (\d+))?, ticks missed \d+, "
                         r"wrong frame (\d+), out of range (\d+), off the route (\d+), cut (\d+), too large (\d+), exceptions (\d+)\n", lg.stdout)
        assert code == 0 and m, (code, lg.stdout, lg.stderr)
        names = ("datagrams", "to sent", "to failed", "to2 sent", "to2 failed", "wrong frame", "out of range", "off", "cut", "too large",
                 "exceptions")
        return {k: int(v) for k, v in zip(names, m.groups()) if v is not None}

    def await_the_last(self, seq, at):
        """The node has ended: wait until the peer has taken its last datagram."""
        with self.changed:
            assert self.changed.wait_for(lambda: self.got[at] and self.got[at][-1].seq >= seq, BOUND_S), "datagram %d never came" % seq

    def check(self):
        """Every datagram taken: the C decoder takes it and reads what clqm reads; no seq comes twice or goes back."""
        with self.changed:
            raw, got = list(self.raw), {a: list(q) for a, q in self.got.items()}
        p = subprocess.run([str(self.decoder)], input="".join(b.hex() + "\n" for _a, b in raw).encode("ascii"), capture_output=True,
                           timeout=BOUND_S, check=True)
        assert p.stdout.decode("ascii").splitlines() == [clqm.result_line(b) for _a, b in raw]
        for qs in got.values():
            assert all(a.seq < b.seq and a.mono_ns < b.mono_ns for a, b in zip(qs, qs[1:]))
            assert all(q.flags & clqm.F_SIM and q.map_id == MAP_ID for q in qs)

    def close(self):
        ids = docker("ps", "-aq", "--filter", "label=%s.run=%s" % (LABEL, self.rid), check=False).stdout.split()
        if ids:
            docker("rm", "-f", "-v", *ids, check=False)


@pytest.fixture
def run(decoder, tmp_path):
    r = Run(tmp_path, decoder)
    try:
        r.open()
        yield r
        r.check()
    finally:
        r.close()


# ============================================================ the made-up town and its messages

MAP_FILE = b"<osm>a made-up map file</osm>\n"
MAP_ID = int.from_bytes(hashlib.sha256(MAP_FILE).digest()[:4], "little")
# East 150 m in two lanes, then a left turn and 100 m north.
TOWN = [(10, [(0, 0), (100, 0)], 0, 50, "Alpha"), (11, [(100, 0), (150, 0)], 0, 0, "Alpha"),
        (20, [(150, 0), (160, 0), (160, 10)], 1, 30, "Linksweg"), (21, [(160, 10), (160, 110)], 0, 50, "Linksweg")]
LANES = (10, 11, 20, 21)
UUIDS = ["%02x0102030405060708090a0b0c0d0e0f" % k for k in (0x10, 0x20)]
CAR = (1, 70.0, 4.0, 0.0, 4.5, 1.8, 1.5)


def make_pack(lanes, map_id=MAP_ID):
    pts, out = [], []
    for lid, line, turn, limit, name in lanes:
        out.append(dict(id=lid, first_point=len(pts), count=len(line), turn=turn, limit=limit, length=1, name=name))
        pts += [(round(x * 100), round(y * 100)) for x, y in line]
    return clmap.encode(map_id, "\u00a9 a made-up map", lanes=out, points=pts)


def pose(x, y, yaw=0.0, speed=8.0, yaw_rate=0.0, **kw):
    return dict({"type": "pose", "frame": "map", "x": x, "y": y, "yaw": yaw, "speed": speed, "yaw_rate": yaw_rate}, **kw)


def route(uuid_=UUIDS[0], lanes=LANES, **kw):
    return dict({"type": "route", "frame": "map", "uuid": uuid_, "lanes": list(lanes), "goal": [161.0, 100.0]}, **kw)


def state(s):
    return {"type": "route_state", "state": s}


def path(points=((30.0, 0.0), (90.0, 0.0)), **kw):
    return dict({"type": "path", "frame": "map", "points": [list(p) for p in points]}, **kw)


def objects(*items, **kw):
    return dict({"type": "objects", "frame": "map", "objects": [list(o) for o in items]}, **kw)


def remaining(distance=205.0, seconds=40.0):
    return {"type": "remaining", "distance": distance, "time": seconds}


def route_id(uuid_=UUIDS[0], lanes=LANES):
    h = 0x811C9DC5
    for b in (bytes.fromhex(uuid_) if isinstance(uuid_, str) else uuid_) + b"".join(struct.pack("<Q", x) for x in lanes):
        h = (h ^ b) * 0x01000193 % 2**32
    return h or 1


def publish_all(peer):
    """Every source alive: the latched two once, the rest again and again."""
    peer.publish(route())
    peer.publish(state(SET))
    for line in (pose(50.0, 0.0), path(), objects(CAR), remaining()):
        peer.publish(line, every=0.05)


def whole(q):
    """Holds something from each source."""
    return bool(q.flags & clqm.F_POSE and q.turn and q.flags & clqm.F_REMAIN and q.has_path and q.has_objects)


def kernel_synced():
    buf = ctypes.create_string_buffer(512)
    rc = ctypes.CDLL(None, use_errno=True).adjtimex(buf)
    return 0 <= rc < 5 and not struct.unpack_from("i", buf, 40)[0] & 0x40          # TIME_ERROR; struct timex's status, STA_UNSYNC


# ============================================================ what the node asks for

def test_the_graph_seven_subscriptions_and_nothing_published(run):
    run.start()
    run.more(1)
    want = {t for t, _typ, _latched in TOPICS.values()} | {"/parameter_events"}         # rclcpp's own, in every node: nothing reads it
    end = time.monotonic() + BOUND_S
    while True:
        g = run.peer.ask("graph", node=NODE)
        if g["seen"] and all(g["subscriptions"].get(t) for t in want):
            break
        assert time.monotonic() < end, g
        time.sleep(0.2)
    for _ in range(10):                                  # an endpoint the graph showed later than these seven
        run.more(3)
        g = run.peer.ask("graph", node=NODE)
        assert set(g["subscriptions"]) == want, g
        assert g["publishers"] == {} and g["services"] == {} and g["clients"] == {}, g
    for topic, typ, latched in TOPICS.values():
        assert g["subscriptions"][topic] == [{
            "node": NODE, "type": typ, "reliability": "RELIABLE" if latched else "BEST_EFFORT",
            "durability": "TRANSIENT_LOCAL" if latched else "VOLATILE"}], topic


# Autoware's own publishers in the pinned image, each started alone with its package's parameters, its output on the topic it
# has in a run (its launch file's, or sdv/carla10's graph).
PUBLISHERS = r"""
conf() { echo "$(ros2 pkg prefix "$1")/share/$1/$2"; }
vehicle=$(conf autoware_vehicle_info_utils config/vehicle_info.param.yaml)
planner() { exec ros2 run autoware_mission_planner_universe route_selector --ros-args -r '~/main/route:=/planning/mission_planning/route'; }
adapi() { exec ros2 run autoware_default_adapi routing_node --ros-args -r __ns:=/adapi/node -r __node:=routing \
	--params-file "$(conf autoware_default_adapi config/default_adapi.param.yaml)"; }
remaining() { exec ros2 run autoware_remaining_distance_time_calculator autoware_remaining_distance_time_calculator_node --ros-args \
	--params-file "$(conf autoware_remaining_distance_time_calculator config/remaining_distance_time_calculator.param.yaml)" \
	-r '~/output/mission_remaining_distance_time:=/planning/mission_remaining_distance_time'; }
validator() { exec ros2 run autoware_planning_validator autoware_planning_validator_node --ros-args -p 'launch_modules:=[""]' \
	--params-file "$(conf autoware_planning_validator config/planning_validator.param.yaml)" --params-file "$vehicle" \
	-r '~/output/trajectory:=/planning/trajectory'; }
simulator() { local p=autoware_simple_planning_simulator
	exec ros2 run $p ${p}_node --ros-args --params-file "$vehicle" --params-file "$(conf $p param/simple_planning_simulator_default.param.yaml)" \
	--params-file "$(conf $p param/vehicle_characteristics.param.yaml)" -p initial_engage_state:=true -p vehicle_model_type:=IDEAL_STEER_VEL \
	-r output/odometry:=/localization/kinematic_state; }
for p in planner adapi remaining validator simulator; do ( $p ) & done
wait
"""


def test_the_pinned_images_own_publishers_offer_what_the_node_asks_for(run):
    """The route, its state, the remaining values, the trajectory and the planning simulator's pose: the real nodes of
    Autoware 2.1.0. The objects' publisher is sdv/carla10/client10.py: its source names its QoS."""
    (run.root / "publishers.sh").write_text(PUBLISHERS, encoding="ascii")
    docker(*run.argv(["bash", RUN_IN + "/publishers.sh"], "autoware", "-d", *LOGS))
    end, offers = time.monotonic() + BOUND_S, {}
    while len(offers) < 5:
        for kind in set(TOPICS) - {"objects", "clock"} - set(offers):
            got = run.peer.ask("offers", topic=TOPICS[kind][0])["publishers"]
            if got:
                offers[kind] = got
        assert time.monotonic() < end, (offers, docker("logs", run.name("autoware"), check=False).stderr[-3000:])
        time.sleep(0.2)
    for kind, got in offers.items():
        _topic, typ, latched = TOPICS[kind]
        assert [g["type"] for g in got] == [typ], kind
        # BEST_EFFORT and VOLATILE are met by any offer; RELIABLE and TRANSIENT_LOCAL only by themselves
        assert not latched or (got[0]["reliability"], got[0]["durability"]) == ("RELIABLE", "TRANSIENT_LOCAL"), (kind, got)
    client = (REPO / "sdv" / "carla10" / "client10.py").read_text(encoding="utf-8")
    assert 'create_publisher(ros.DetectedObjects, OBJECTS_TOPIC, _qos(ros, "VOLATILE"))' in client
    assert 'OBJECTS_TOPIC = "%s"' % TOPICS["objects"][0] in client


# ============================================================ what the messages become

def test_one_pass_over_made_up_messages_every_field_in_its_place(run):
    run.start()
    run.peer.publish(route())
    run.peer.publish(state(SET))
    run.peer.publish(path(((30.0, 1.0), (90.0, 1.0))), every=0.05)
    run.peer.publish(objects((1, 70.0, 1.0, 0.5, 4.5, 1.8, 1.5), (6, 50.0, 22.0, 0.0, 1.7, 0.6, 1.2), (5, 28.0, 1.0, -3.0, 2.0, 0.8, 1.4, 1)),
                     every=0.05)
    run.peer.publish(remaining(205.0, 40.0), every=0.05)
    run.peer.publish(pose(50.0, 1.0, 0.0, 8.25, -0.125), every=0.05)
    synced, before = kernel_synced(), time.time()
    q, _i = run.await_("a whole datagram", whole)
    after = time.time()
    assert (q.x, q.y, q.heading, q.speed, q.yaw) == (5000, 100, 0, 825, -125)
    assert (q.route_id, q.turn, q.turn_dist, q.street, q.limit) == (route_id(), 1, 1000, b"Linksweg", 50)
    assert (q.remain_dm, q.remain_s) == (2050, 40)
    assert q.path == [(200 * k, 0) for k in range(21)]
    assert [(o.cls, o.x, o.y, o.heading, o.length, o.width, o.height) for o in q.objects] == [
        (1, 2000, 0, 2865, 45, 18, 15), (5, 0, 2100, 0, 17, 6, 12), (4, -2200, 0, 18811, 20, 8, 14)]
    if synced == kernel_synced():                        # the kernel's word did not change meanwhile
        assert bool(q.flags & clqm.F_ARRIVAL) == synced
    if q.flags & clqm.F_ARRIVAL:                         # --utc-offset-min 60
        assert q.arrival in {(t // 60 + 60) % 1440 for t in range(int(before) + 38, int(after) + 42)}
    # on the last lane, the heading of a rotation that is not about z alone: 90 degrees left, then the nose down 0.2 rad
    half, s, c = 2 ** -0.5, 0.09983341664682815, 0.9950041652780258
    run.peer.publish(pose(160.0, 50.0, quat=[-half * s, half * s, half * c, half * c]), every=0.05)
    run.peer.publish(route(UUIDS[1]))                    # a new route: the car's place on it is looked for anew
    q, _i = run.await_("the pose on the last lane of a new route", lambda q: q.y == 5000 and q.route_id == route_id(UUIDS[1]))
    assert (q.x, q.heading, q.turn, q.turn_dist, q.limit) == (16000, 9000, 4, 500, 50)
    counts = run.stop()
    assert all(counts[k] == 0 for k in ("to failed", "wrong frame", "out of range", "off", "cut", "too large", "exceptions")), counts


def test_a_clock_that_does_not_run_with_the_wall_takes_the_speed_and_the_arrival_away(run):
    """T1 of the core, live. Arrival needs a kernel that says its clock is synchronized, so it is asked for only where it was there."""
    run.start()
    publish_all(run.peer)
    q, _i = run.await_("a whole datagram", whole)
    assert q.speed == 800 and (not kernel_synced() or q.flags & clqm.F_ARRIVAL)
    for rate in (0.5, 0.0, 1.25):                        # slow, paused, fast; the first message of a clock says nothing of its rate
        run.peer.publish({"type": "clock", "rate": rate}, every=0.02)
        _q, i = run.await_("the clock's first word", lambda q: q.speed == 0, since=run.now())
        for q in run.got[TO][i:run.more(60)]:
            assert not q.speed and not q.yaw and not q.flags & clqm.F_ARRIVAL and q.flags & clqm.F_REMAIN, q
    run.peer.publish({"type": "clock", "rate": 1.0}, every=0.02)
    q, i = run.await_("a clock that runs with the wall", lambda q: q.speed == 800, since=run.now())
    assert not kernel_synced() or q.flags & clqm.F_ARRIVAL
    run.peer.ask("stop", type="clock")
    run.await_("the clock's silence", lambda q: q.speed == 0 and whole(q), since=run.now())


def test_a_route_with_no_uuid_goes_by_its_stamp(run):
    run.start()
    run.peer.publish(state(SET))
    for stamp in ((3, 4), (5, 6)):
        run.peer.publish(route("00" * 16, stamp=stamp))
        run.await_("the route's id", lambda q, s=stamp: q.route_id == route_id(struct.pack("<iI", *s)))


# ============================================================ who comes first, who stops

@pytest.mark.parametrize("taken", ["route", "route_state"])
@pytest.mark.parametrize("published", ["route", "route_state"])
def test_a_late_node_goes_by_the_order_the_latched_two_were_published_in(run, published, taken):
    """The route and ARRIVED are both there before the node, the one named published first. Is that the route, the car has
    arrived on it, and that is shown. Is it the ARRIVED, it was another route's, and nothing is shown. Which of them the node
    takes first makes no difference: the other's container is paused until the node has acknowledged that one."""
    lines, other = {"route": route(), "route_state": state(ARRIVED)}, {"route": "route_state", "route_state": "route"}
    peers = {}
    for kind in (published, other[published]):
        peers[kind] = Peer(run, kind)
        peers[kind].publish(lines[kind])
    docker("pause", run.name(other[taken]))
    run.start()
    peers[taken].delivered(taken)
    run.more(10)
    docker("unpause", run.name(other[taken]))
    peers[other[taken]].delivered(other[taken])
    if published == "route":
        q, _i = run.await_("the arrival", lambda q: q.turn)
        assert (q.turn, q.turn_dist, q.route_id) == (4, 0, route_id())
    run.more(10)
    end = run.now()
    peers["route_state"].publish(state(SET))
    run.await_("the route once its state is SET", lambda q: q.route_id == route_id() and not q.turn, since=end)
    if published == "route_state":
        assert not any(q.turn for q in run.got[TO]) and not any(q.route_id for q in run.got[TO][:end]), "another route's arrival is shown"


def test_each_source_stops_alone_its_age_is_its_arrivals_and_the_others_go_on(run):
    run.start()
    publish_all(run.peer)
    ages = {"path": lambda q: q.path_age if q.has_path else None, "objects": lambda q: q.obj_age if q.has_objects else None,
            "remaining": lambda q: q.remain_age if q.flags & clqm.F_REMAIN else None,
            "pose": lambda q: q.pose_age if q.flags & clqm.F_POSE else None}
    lines = {"path": path(), "objects": objects(CAR), "remaining": remaining()}

    def arrival(q, kind):
        """The message's arrival [ms] on the sender's clock, up to 1 ms late (the age is cut to whole ms); None with no message."""
        age = ages[kind](q)
        return None if age is None else q.mono_ns / 1e6 - age

    def newer(kind, than, since):
        run.await_("a newer %s" % kind, lambda q: (arrival(q, kind) or 0.0) > than + 1.0, since=since)

    run.await_("a whole datagram", whole)
    for kind, line in lines.items():
        run.peer.ask("stop", type=kind)
        # its last message goes on being sent, with the age its arrival gives it
        _q, i = run.await_("the %s growing old" % kind, lambda q, k=kind: whole(q) and ages[k](q) > 2000, since=run.now())
        j = run.more(20)
        kept = [arrival(q, kind) for q in run.got[TO][i:j] if kind == "remaining" or q.flags & clqm.F_POSE]
        assert None not in kept and max(kept) - min(kept) < 1.0, "an age that is not its message's"
        for other in sorted(set(ages) - {kind}):
            newer(other, max(a for a in (arrival(q, other) for q in run.got[TO][:j]) if a is not None), j)
        run.peer.publish(line, every=0.05)
        newer(kind, kept[-1], j)
    # the pose: with it goes all that needs it, and nothing else
    run.peer.ask("stop", type="pose")
    _q, i = run.await_("the pose gone", lambda q: not q.flags & clqm.F_POSE, since=run.now())
    for q in run.got[TO][i:run.more(20)]:
        assert not q.flags & clqm.F_POSE and not q.nsections and not q.turn and not q.limit, q
        assert q.route_id == route_id() and q.flags & clqm.F_REMAIN, q
    assert all(q.pose_age <= 500 for q in run.got[TO])
    run.peer.publish(pose(50.0, 0.0), every=0.05)
    run.await_("a whole datagram again", whole, since=i)
    # the latched two: what was said stands, their publishers gone
    for kind in ("route", "route_state"):
        run.peer.ask("stop", type=kind)
    run.more(20)
    run.await_("the route still there", whole, since=run.now())


# ============================================================ what must not end it

def test_malformed_and_huge_messages_take_their_own_part_away_and_nothing_else(run):
    run.start()
    peer = run.peer
    publish_all(peer)
    run.await_("a whole datagram", whole)
    good = {"pose": pose(50.0, 0.0), "path": path(), "objects": objects(CAR), "remaining": remaining(), "route": route(),
            "route_state": state(SET)}

    def then(what, pred):
        return run.await_(what, pred, since=run.now())[0]

    def restore(kind):
        peer.publish(good[kind], **({} if TOPICS[kind][2] else {"every": 0.05}))
        then("all of it again after the %s" % kind, lambda q: whole(q) and not q.flags & clqm.F_CUT and q.limit == 50)

    # a message cut short, and one that says it holds far more than it does
    for line in good.values():
        for n in (1, 9, 16):
            peer.ask("broken", line=line, cut=n)
    for kind in ("path", "objects"):                     # the list's length, after the CDR's header, the stamp and "map"
        peer.ask("broken", line=good[kind], cut=0, put=[20, "ffffff7f"])
    # DDS pads what is cut, so one cut by a byte or two may still be read, as another state say: the next good one mends it
    peer.publish(good["route"])
    peer.publish(good["route_state"])
    restore("pose")
    # values the wire cannot hold
    for line in (pose(50.0, 0.0, quat=[0.0, 0.0, 0.0, 0.0]), pose("nan", 0.0), pose(1e300, 0.0)):
        peer.publish(line, every=0.05)
        q = then("no pose", lambda q: not q.flags & clqm.F_POSE)
        assert q.route_id and not q.nsections
        restore("pose")
    for items, left in (((CAR, (1, "inf", 0, 0, 4, 2, 1)), 1), ((CAR, CAR[:4] + (0.0, 0.0, 1.0, 2)), 1), (((1, 60.0, 0, "nan", 4, 2, 1),), None)):
        peer.publish(objects(*items), every=0.05)
        q = then("a list with one lost", lambda q: q.flags & clqm.F_POSE and q.flags & clqm.F_CUT)
        assert (len(q.objects) if q.has_objects else None) == left
        restore("objects")
    # at the node's bound, and one over it
    peer.publish(path(count=4096), every=0.2)
    then("the longest path", lambda q: len(q.path) == 60)
    peer.publish(path(count=4097), every=0.2)
    then("no path of a longer one", lambda q: q.flags & clqm.F_POSE and not q.has_path and q.has_objects)
    restore("path")
    peer.publish(objects(count=512), every=0.2)
    then("the nearest 32", lambda q: len(q.objects) == 32 and q.flags & clqm.F_CUT)
    peer.publish(objects(count=513), every=0.2)
    then("no list of a longer one, and the reader told", lambda q: q.has_path and not q.has_objects and q.flags & clqm.F_CUT)
    restore("objects")
    peer.publish(route(UUIDS[1], count=4097))
    then("a new route with no place on it", lambda q: q.flags & clqm.F_POSE and q.route_id == route_id(UUIDS[1], ())
         and not q.turn and not q.limit)
    restore("route")
    counts = run.stop()
    assert counts["too large"] >= 3 and counts["out of range"] >= 5 and counts["to sent"] == counts["datagrams"], counts


# ============================================================ the sockets, the end, the refusals

@pytest.mark.parametrize("closed,opened", [(TO2, TO), (TO, TO2)], ids=["to2-closed", "to-closed"])
def test_a_closed_destination_holds_the_other_back_by_nothing(run, closed, opened):
    run.start("--to2", TO2, listen=(opened,))
    run.peer.publish(pose(50.0, 0.0), every=0.05)
    run.more(20, at=opened)
    run.peer.ask("listen", address=closed)               # a reader that comes late gets the feed
    run.more(20, at=closed)
    counts, names = run.stop(), {TO: "to", TO2: "to2"}
    assert counts[names[opened] + " sent"] == counts["datagrams"] and counts[names[opened] + " failed"] == 0
    assert counts[names[closed] + " failed"] >= 1
    assert counts[names[closed] + " sent"] + counts[names[closed] + " failed"] == counts["datagrams"]
    for at in (TO, TO2):
        run.await_the_last(counts["datagrams"], at)
    by_seq = {a: {clqm.decode(b).seq: b for at, b in run.raw if at == a} for a in (TO, TO2)}
    both = set(by_seq[TO]) & set(by_seq[TO2])
    assert both and all(by_seq[TO][s] == by_seq[TO2][s] for s in both), "both get the same bytes"


@pytest.mark.parametrize("how,alive", [(("stop", "-t", str(BOUND_S)), True), (("stop", "-t", str(BOUND_S)), False), (("kill", "-s", "INT"), True)],
                         ids=["docker-stop", "docker-stop-with-no-source", "sigint"])
def test_a_signal_ends_it_with_its_one_line_and_nothing_after_it(run, how, alive):
    """docker stop kills what has not ended after its grace; the grace is BOUND_S, so it is only a node that takes no signal
    that is killed, and its exit status is then not 0."""
    run.start()
    if alive:
        publish_all(run.peer)
        run.await_("a whole datagram", whole)
    else:
        run.more(1)
    counts = run.stop(how)
    run.await_the_last(counts["datagrams"], TO)
    run.peer.ask("offers", topic="/nothing")             # what came before this answer has been taken
    assert run.got[TO][-1].seq == counts["datagrams"] == counts["to sent"], "a datagram after the counted ones"


def test_the_refusals_come_before_ros_and_echo_nothing(run, bi):
    n = itertools.count()

    def refused(*cmd):
        p = docker(*run.argv([NODE_IN, *cmd], "refused-%d" % next(n)), check=False)
        return p.returncode, p.stdout, p.stderr

    assert refused("--sources") == (0, bi.sources_sha256() + "\n", "")
    good = ["--map-file", RUN_IN + "/map.osm", "--pack", RUN_IN + "/pack.qcm", "--bind", BIND, "--to", TO, "--utc-offset-min", "60"]
    usage = "usage: sdv_scene_node --map-file F --pack P --bind A --to A [--to2 A] --utc-offset-min N\nsdv_scene_node: "
    literal = "not an IPv4 literal in loopback or RFC 1918\n"
    for cmd, why in ((good[:-2], "--utc-offset-min is required\n"), (good + ["--ros-args", "-r"], "an unknown, repeated or unfinished option\n"),
                     (good[:7] + ["203.0.113.7"] + good[8:], "--to: " + literal), (good + ["--to2", "localhost"], "--to2: " + literal),
                     (good + ["--to2", TO], "--to2 is --to\n"), (good[:-1] + ["841"], "--utc-offset-min: not whole minutes in -720..840\n")):
        assert refused(*cmd) == (2, "", usage + why)
    (run.root / "other.qcm").write_bytes(make_pack(TOWN, MAP_ID ^ 1))
    assert refused(*[a.replace("pack.qcm", "other.qcm") for a in good]) == (1, "", "sdv_scene_node: the pack was not made from this map file\n")
    assert refused(*[a.replace("map.osm", "none") for a in good]) == (1, "", "sdv_scene_node: the map file: missing\n")


# ============================================================ the drive state's node

SILENCE_MS = 300                                         # drive_core.hpp's HEARTBEAT_MAX_NS, read there by the test below
STOP, AUTONOMOUS, NORMAL, OPERATING = 1, 2, 1, 2
BY_AUTOWARE, BY_HAND = 1, 4                            # ControlModeReport's AUTONOMOUS and MANUAL


def heartbeat():
    return {"type": "heartbeat"}


def mode(m, control=True, transition=False):
    return {"type": "mode", "mode": m, "control": control, "transition": transition}


def mrm(s):
    return {"type": "mrm", "state": s}


def control(report):
    return {"type": "control", "report": report}


class Drive:
    """The drive state's node in a run, and its lines."""

    def __init__(self, run):
        self.run = run
        docker(*run.argv([DRIVE_IN], "node", "-d", *LOGS))

    def lines(self):
        lg = docker("logs", self.run.name("node"))
        assert lg.stderr == "", lg.stderr[-2000:]
        whole_lines = lg.stdout[:lg.stdout.rfind("\n") + 1]
        return [json.loads(ln) for ln in whole_lines.splitlines()], whole_lines

    def await_(self, what, pred, since=0):
        """The lines once one from the since-th on is as pred says, and its index."""
        end = time.monotonic() + BOUND_S
        while True:
            got, _text = self.lines()
            for i, x in enumerate(got[since:], since):
                if pred(x):
                    return got, i
            assert time.monotonic() < end, "%s: not in %d lines, the last %s" % (what, len(got), got[-5:])
            time.sleep(0.2)

    def says(self, line, since=0):
        return self.await_(str(line), lambda x: {k: v for k, v in x.items() if k != "t"} == line, since)

    def stop(self, sig="TERM"):
        docker("kill", "-s", sig, self.run.name("node"))
        return int(docker("wait", self.run.name("node"), timeout=2 * BOUND_S).stdout)


def judged(text):
    """The changes of what sdv-drive-state's rules make of the node's lines, asked at each heartbeat; None is no value."""
    spec = importlib.util.spec_from_file_location("_sdv_cpp_build_image_scenenode", str(REPO / "sdv" / "cpp" / "build_image.py"))
    assert spec is not None and spec.loader is not None
    cpp = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    spec.loader.exec_module(cpp)
    sys.dont_write_bytecode = saved
    cache = Path(os.environ.get("SDVCPP_CACHE", "~/.cache/sdvcpp")).expanduser()
    binary = cache / "amd64" / "drive_vectors" / cpp.sources_sha256("drive_vectors") / "drive_vectors"
    if not binary.is_file():
        skip_or_fail("no drive_vectors of this tree (sdv/cpp/build_image.py build --arch amd64 --targets drive_vectors --extract)")
    steps = []
    for ln in text.splitlines():
        steps.append(ln)
        if '"heartbeat"' in ln:
            steps.append("?%d" % json.loads(ln)["t"])
    p = subprocess.run([str(binary)], input=json.dumps(steps) + "\n", capture_output=True, text=True, timeout=BOUND_S, check=True)
    return [v for v, _ in itertools.groupby(json.loads(p.stdout))]


def silences(got):
    """The indices of the heartbeats that end a silence."""
    beats = [(i, x["t"]) for i, x in enumerate(got) if x["type"] == "heartbeat"]
    return [i for (_h, a), (i, b) in zip(beats, beats[1:]) if b - a > SILENCE_MS]


def test_the_silence_is_the_programs_own_and_is_three_of_the_heartbeats_periods():
    core = (REPO / "sdv" / "cpp" / "drivestate" / "drive_core.hpp").read_text(encoding="utf-8")
    assert re.findall(r"HEARTBEAT_MAX_NS = (\d+) \* std::int64_t\{1000000\};", core) == [str(SILENCE_MS)]
    assert "drive::HEARTBEAT_MAX_NS" in (PKG / "src" / "sdv_drive_node.cpp").read_text(encoding="utf-8")


def test_the_drive_nodes_graph_four_subscriptions_and_nothing_published(run):
    d = Drive(run)
    run.peer.publish(heartbeat(), every=0.05)
    d.says(heartbeat())
    want = {t for t, *_ in DRIVE_TOPICS.values()} | {"/parameter_events"}
    end = time.monotonic() + BOUND_S
    while True:
        g = run.peer.ask("graph", node=DRIVE_NODE)
        if g["seen"] and all(g["subscriptions"].get(t) for t in want):
            break
        assert time.monotonic() < end, g
        time.sleep(0.2)
    assert set(g["subscriptions"]) == want and g["publishers"] == {} and g["services"] == {} and g["clients"] == {}, g
    for topic, typ, reliability, durability in DRIVE_TOPICS.values():
        assert {"node": DRIVE_NODE, "type": typ, "reliability": reliability, "durability": durability} in g["subscriptions"][topic], g
    assert d.stop() == 0


def test_a_late_drive_node_finds_the_states_and_every_change_becomes_a_line(run):
    run.peer.publish(mode(STOP, False))
    run.peer.publish(mrm(NORMAL))
    run.peer.publish(heartbeat(), every=0.05)
    d = Drive(run)
    d.says(mode(STOP, False))
    d.says(mrm(NORMAL))
    for line in (mode(AUTONOMOUS, True, True), mode(AUTONOMOUS), mrm(OPERATING), control(BY_AUTOWARE), mode(AUTONOMOUS, False),
                 control(BY_HAND), mode(STOP, False), mrm(NORMAL)):
        _got, i = d.says(heartbeat())
        run.peer.publish(line, **({"every": 0.05} if line["type"] == "control" else {}))     # not latched: as a vehicle's interface does
        _got, i = d.says(line, since=i)
        d.says(heartbeat(), since=i)
    assert d.stop("INT") == 0
    got, text = d.lines()
    assert all(a["t"] <= b["t"] for a, b in zip(got, got[1:]))
    # a busy PC may add a silence, after which nothing is known for a moment
    assert [v for v, _ in itertools.groupby(x for x in judged(text) if x)] == [[0, 0], [1, 0], [2, 2], [0, 0]], text[-3000:]


def test_after_a_silence_the_drive_node_asks_for_the_states_anew(run):
    run.peer.publish(mode(AUTONOMOUS))
    run.peer.publish(mrm(NORMAL))
    run.peer.publish(heartbeat(), every=0.05)
    d = Drive(run)
    d.says(mode(AUTONOMOUS))
    d.says(mrm(NORMAL))
    run.peer.publish(heartbeat())                        # once, and no more
    time.sleep(1.0)                                      # a silence can only be longer than this
    before = len(d.lines()[0])
    run.peer.publish(heartbeat(), every=0.05)
    _got, i = d.says(heartbeat(), since=before)
    for line in (mode(AUTONOMOUS), mrm(NORMAL)):         # nobody published them again
        _got, k = d.says(line, since=i)
        d.says(heartbeat(), since=k)
    assert d.stop() == 0
    got, text = d.lines()
    ends = silences(got)
    assert ends and ends[-1] >= i
    for kind in ("mode", "mrm"):
        assert 2 <= sum(x["type"] == kind for x in got) <= 1 + len(ends), "asked for at the start and after each silence only"
    seen = judged(text)
    assert None in seen[1:] and seen[-1] == [1, 0], "unknown at the heartbeat that ends the silence, then known again"


# Autoware's own AD API nodes, each with its package's parameters and the name it has in a run.
ADAPI = r"""
p=autoware_default_adapi_universe
conf=$(ros2 pkg prefix $p)/share/$p/config/default_adapi.param.yaml
for n in heartbeat operation_mode fail_safe; do
	ros2 run $p ${n}_node --ros-args -r __ns:=/adapi/node -r __node:=$n --params-file "$conf" &
done
wait
"""


def test_autowares_own_nodes_offer_what_the_drive_node_asks_for_and_their_heartbeat_is_no_silence(run):
    """The heartbeat, the operation mode and the fail-safe nodes of Autoware 2.1.0. What the two states are in a drive is not
    shown: the nodes behind them do not run."""
    (run.root / "adapi.sh").write_text(ADAPI, encoding="ascii")
    docker(*run.argv(["bash", RUN_IN + "/adapi.sh"], "autoware", "-d", *LOGS))
    d = Drive(run)
    end, offers = time.monotonic() + BOUND_S, {}
    while len(offers) < 3:
        for kind in set(ADAPI_KINDS) - set(offers):
            got = run.peer.ask("offers", topic=DRIVE_TOPICS[kind][0])["publishers"]
            if got:
                offers[kind] = [(g["type"], g["reliability"], g["durability"]) for g in got]
        assert time.monotonic() < end, (offers, docker("logs", run.name("autoware"), check=False).stderr[-3000:])
        time.sleep(0.2)
    assert offers == {kind: [DRIVE_TOPICS[kind][1:]] for kind in ADAPI_KINDS}
    # A busy PC may stretch a period, never all of them: most heartbeats must come within the bound.
    end = time.monotonic() + BOUND_S
    while sum(x["type"] == "heartbeat" for x in d.lines()[0]) < 40:
        assert time.monotonic() < end
        time.sleep(0.5)
    got, text = d.lines()
    assert len(silences(got)) < 10, "the heartbeat's period is not well within the bound"
    assert d.stop() == 0
    assert set(map(str, judged(text))) <= {"None", "[0, 0]"}, "nothing drives, so nothing is engaged and nothing is asked for"


def test_the_drive_nodes_end_and_refusals(run, bi):
    p = docker(*run.argv([DRIVE_IN, "--sources"], "sources"), check=False)
    assert (p.returncode, p.stdout, p.stderr) == (0, bi.sources_sha256() + "\n", "")
    p = docker(*run.argv([DRIVE_IN, "--ros-args"], "refused"), check=False)
    assert (p.returncode, p.stdout, p.stderr) == (2, "", "usage: sdv_drive_node\n")
    # its reader goes away: `true` reads nothing, and the first heartbeat's line finds no pipe
    run.peer.publish(heartbeat(), every=0.05)
    p = docker(*run.argv(["bash", "-c", DRIVE_IN + " | true; echo ${PIPESTATUS[0]}"], "gone", *LOGS), timeout=2 * BOUND_S)
    assert p.stdout == "1\n" and p.stderr == "sdv_drive_node: fatal: ROS did not start, or stdout is gone\n"
