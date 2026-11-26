#!/usr/bin/env python3
"""pubcheck10.py -- the publisher checks of CARLA 1.0's native path: who publishes what in the ROS graph, read once after
every container of a run is up and before its first route, and again after its last drive (sdv/carla10; SDV Phase 9's
CARLA 1.0 switch). An rclpy node in a container of the client image (aw-pubcheck10), mounted read-only from the export,
judging with the pure functions below. It replaces sdv/carlaif/pubcheck.py's items on the 1.0 path; that file stays, for
0.10.0.

The switch's specification, its 5.1 (the project's local design notes; not in this tree). Arm A (O6) and steering option (c)
(O5) are its form: arm B, option K and a shim are not this file's.

    pubcheck10.py --log FILE [--capture FILE] [--settle-s S] [--out FILE]

--log is `docker logs` of the client (client10.py) as text, kept in the run directory, never in a record; --capture is a
take's capture.json as sdv/carla10/follow10.py writes it when the take ends, judged as the file given (follow010.py's keys:
refused, world_settings with its first read at attach, physics_read.steering_curve), and the read after the last drive is made
without it. The node waits --settle-s seconds (a design value, 5: discovery on one host's loopback) while spinning, reads
every topic's publishers and subscriptions and the nodes, and judges:

  item 1  exactly one publisher on each of ONE_PUBLISHER's topics, the node named beside it where the project names it: the
          kinematic state (arm A's node, odom1_10.py) and the glue's private odometry (carla_state_publisher, remapped there by
          launch/sdv_state10.launch.py); the acceleration (twist2accel, upstream's name, not judged); the converter's twist (the
          velocity converter); /clock, the GNSS pose and the six /vehicle/status reports, one endpoint each of the server's,
          node BARE_DDS_NODE (its endpoints carry no ROS node); the obstacle cloud (empty_cloud.py); the occupancy grid
          (upstream's node, not judged). One publisher is not one message: that the kinematic state carries one message per
          stamp needs a message-stream check; this check reads endpoints;
  item 2  no publisher on /control/command/actuation_cmd, and no reader there but the AD API's node ADAPI_NODE, by its fully
          qualified name, with no slash in the node's own name (Autoware's default AD API reads the actuation command); no
          endpoint at all on any topic under /sdv/steershim (no converter, no shim);
  item 3  on /control/command/control_cmd exactly one subscription of the server's (BARE_DDS_NODE) and exactly one of the
          claim node's (sdv/ctl/ctl_claim_node.py);
  item 4  no publisher on any topic under /sensing/lidar or /sensing/camera (a subscriber is no sensor), no node whose name
          begins with rviz;
  item 5  the client's line saying the curve read back is the flattening (client10.CURVE_LINE, the end of a line, so a
          docker timestamp before it is allowed) and no line refusing the curve (client10.CURVE_REFUSED); with --capture, the
          take as follow10.py wrote it: not refused; its first world settings read at attach, synchronous at the client's
          STEP_S; and its steering curve read whole equal to the flattening (1.0's read has no 0.10.0 prefix);
  item 6  exactly one publisher on the detection objects, the client (client10.NODE_NAME);
  item 7  /tf: exactly one endpoint of carla_state_publisher's; and on /tf and /tf_static none of the server's, none of arm
          A's node and none of the client's (the server publishes no transform). Any other publisher (robot_state_publisher,
          which publishes the vehicle description's own links) is recorded, not judged: a graph read cannot tell which
          transforms a publisher sends, so "map to base_link from carla_state_publisher alone" rests on those endpoints and
          on set_publish_tf(False), which the client reads back.

Each problem is printed as `item N: ...`, then one JSON record (also to --out); exit 0 when there is none, 1 when there
is one (the caller then stops the run before any drive), 2 when the log or the take cannot be read (a take that is not
a JSON object is one), rclpy cannot be imported, rclpy cannot start or the graph cannot be read (no item is judged
then), or the record cannot be written: pubcheck.py's codes. No timer, no publisher, no subscription of its own, no
parameter services; rclpy is given the program's name alone, and the node ignores the context's global arguments. The
client's and arm A's names are read from their files (loaded by their paths), so the check and the nodes cannot drift
apart.

DOES NOT SHOW: an endpoint discovery has not shown by the end of the settle; that a publisher publishes (a count of
endpoints, not of messages); one message per stamp; which transforms /tf carries; that the grid is made from the cloud; any
timing.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = Path(__file__).resolve().parent
# the tree is mounted read-only in the container; a run from a writable tree must leave no __pycache__
sys.dont_write_bytecode = True


def _by_file(key: str, path: Path) -> Any:
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


_CLIENT = _by_file("_sdv_client10_for_pubcheck10", HERE / "client10.py")
_ODOM1 = _by_file("_sdv_odom1_10_for_pubcheck10", HERE / "odom1_10.py")

NODE_NAME = "sdv_pubcheck10"
BARE_DDS_NODE = "_CREATED_BY_BARE_DDS_APP_"              # every endpoint of the 1.0 server's native interface
CLIENT_NODE = _CLIENT.NODE_NAME
OBJECTS_TOPIC = _CLIENT.OBJECTS_TOPIC
ODOM1_NODE = _ODOM1.NODE_NAME
PRIVATE = _ODOM1.PRIVATE
TWIST = _ODOM1.TWIST
KINEMATIC_STATE = _ODOM1.OUT
CSP_NODE = "carla_state_publisher"                       # launch/sdv_state10.launch.py's names (a test holds them equal)
CONVERTER_NODE = "autoware_vehicle_velocity_converter"
CLOUD_NODE = "sdv_empty_cloud"                           # sdv/carlaif/empty_cloud.py's NODE_NAME
CLAIM_NODE = "ctl_claim_node"                            # sdv/ctl/ctl_claim_node.py's NODE_NAME
CONTROL_TOPIC = "/control/command/control_cmd"
STATUS_TOPICS = ("/vehicle/status/velocity_status", "/vehicle/status/steering_status", "/vehicle/status/gear_status",
                 "/vehicle/status/control_mode", "/vehicle/status/turn_indicators_status", "/vehicle/status/hazard_lights_status")
BARE = "<the server>"                                    # ONE_PUBLISHER's mark for one endpoint of BARE_DDS_NODE
# item 1: (topic, the one publisher: "/node", BARE, or None where no file of the project names that node)
ONE_PUBLISHER: Tuple[Tuple[str, Optional[str]], ...] = (
    (KINEMATIC_STATE, "/" + ODOM1_NODE),
    (PRIVATE, "/" + CSP_NODE),
    ("/localization/acceleration", None),
    (TWIST, "/" + CONVERTER_NODE),
    ("/clock", BARE),
    ("/sensing/gnss/pose_with_covariance", BARE),
) + tuple((t, BARE) for t in STATUS_TOPICS) + (
    ("/perception/obstacle_segmentation/pointcloud", "/" + CLOUD_NODE),
    ("/perception/occupancy_grid_map/map", None),
)
ACTUATION_TOPIC = "/control/command/actuation_cmd"
ADAPI_NODE = "/adapi/node/vehicle_command"               # item 2: the one reader allowed on ACTUATION_TOPIC, by /namespace/name
NO_ENDPOINT_PREFIXES = ("/sdv/steershim",)
FORBIDDEN_PREFIXES = ("/sensing/lidar", "/sensing/camera")
TF_TOPIC = "/tf"
TF_STATIC_TOPIC = "/tf_static"
SETTLE_S = 5.0
STEP_TOL = 1e-9

Graph = Dict[str, Any]
Endpoints = List[Dict[str, str]]


def fq(ep: Dict[str, str]) -> str:
    """An endpoint's node as /namespace/name."""
    ns = ep.get("namespace") or "/"
    return ns.rstrip("/") + "/" + ep["node"]


def is_bare(ep: Dict[str, str]) -> bool:
    return ep.get("node") == BARE_DDS_NODE


def name_of(ep: Dict[str, str]) -> str:
    """How the record and the problems name an endpoint's node: the server's by BARE_DDS_NODE, any other as /namespace/name."""
    return BARE_DDS_NODE if is_bare(ep) else fq(ep)


def _names(eps: Endpoints) -> str:
    return ", ".join(name_of(e) for e in eps) or "none"


def _under(topic: str, prefixes: Sequence[str]) -> bool:
    return any(topic == p or topic.startswith(p + "/") for p in prefixes)


def judge(graph: Graph, log_text: str, capture: Optional[Dict[str, Any]] = None) -> List[str]:
    """Every problem with the graph (publishers and subscriptions by topic, each endpoint {node, namespace, type}; the nodes as
    [name, namespace]), the client's log and, when given, the take's capture, each as `item N: ...`."""
    out: List[str] = []
    pubs: Dict[str, Endpoints] = graph.get("publishers") or {}
    subs: Dict[str, Endpoints] = graph.get("subscriptions") or {}
    nodes = [(str(n[0]), str(n[1])) for n in graph.get("nodes") or []]
    for topic, who in ONE_PUBLISHER:
        eps = pubs.get(topic, [])
        if len(eps) != 1:
            out.append("item 1: %d publishers on %s (%s), not exactly one" % (len(eps), topic, _names(eps)))
        elif who == BARE and not is_bare(eps[0]):
            out.append("item 1: the publisher on %s is %s, not the server's (%s)" % (topic, name_of(eps[0]), BARE_DDS_NODE))
        elif who not in (None, BARE) and (is_bare(eps[0]) or fq(eps[0]) != who):
            out.append("item 1: the publisher on %s is %s, not %s" % (topic, name_of(eps[0]), who))
    for topic in sorted(set(pubs) | set(subs)):
        eps = pubs.get(topic, []) + subs.get(topic, [])
        if topic == ACTUATION_TOPIC:
            writers = pubs.get(topic, [])
            others = [e for e in subs.get(topic, []) if fq(e) != ADAPI_NODE or "/" in e["node"]]
            if writers:
                out.append("item 2: %d publishers on %s (%s): no publisher there; no converter and no shim on the 1.0 path"
                           % (len(writers), topic, _names(writers)))
            if others:
                out.append("item 2: %d other readers on %s (%s): the one reader allowed there is %s; no converter and no shim on"
                           " the 1.0 path" % (len(others), topic, _names(others), ADAPI_NODE))
        elif eps and _under(topic, NO_ENDPOINT_PREFIXES):
            out.append("item 2: %d endpoints on %s (%s): no converter and no shim on the 1.0 path" % (len(eps), topic, _names(eps)))
    readers = subs.get(CONTROL_TOPIC, [])
    server = [e for e in readers if is_bare(e)]
    claim = [e for e in readers if not is_bare(e) and fq(e) == "/" + CLAIM_NODE]
    if len(server) != 1:
        out.append("item 3: %d subscriptions of the server's (%s) on %s, not exactly one" % (len(server), BARE_DDS_NODE, CONTROL_TOPIC))
    if len(claim) != 1:
        out.append("item 3: %d subscriptions of /%s on %s, not exactly one" % (len(claim), CLAIM_NODE, CONTROL_TOPIC))
    for topic in sorted(pubs):
        if pubs[topic] and _under(topic, FORBIDDEN_PREFIXES):
            out.append("item 4: a publisher on %s (%s)" % (topic, _names(pubs[topic])))
    for name, ns in nodes:
        if name.startswith("rviz"):
            out.append("item 4: a node %s" % (ns.rstrip("/") + "/" + name))
    lines = [ln.strip() for ln in log_text.splitlines()]
    if not [ln for ln in lines if ln.endswith(_CLIENT.CURVE_LINE)]:
        out.append("item 5: the client's log has no line %r" % _CLIENT.CURVE_LINE)
    refused = [ln for ln in lines if _CLIENT.CURVE_REFUSED in ln]
    if refused:
        out.append("item 5: the client's log refuses the curve: %s" % refused[0])
    if capture is not None:
        out.extend("item 5: " + p for p in take_problems(capture))
    eps = pubs.get(OBJECTS_TOPIC, [])
    if len(eps) != 1 or is_bare(eps[0]) or fq(eps[0]) != "/" + CLIENT_NODE:
        out.append("item 6: the publishers on %s are %s, not the client (/%s) alone" % (OBJECTS_TOPIC, _names(eps), CLIENT_NODE))
    tf = pubs.get(TF_TOPIC, [])
    csp = [e for e in tf if not is_bare(e) and fq(e) == "/" + CSP_NODE]
    if len(csp) != 1:
        out.append("item 7: %d publishers of /%s on %s, not exactly one" % (len(csp), CSP_NODE, TF_TOPIC))
    for topic in (TF_TOPIC, TF_STATIC_TOPIC):
        for e in pubs.get(topic, []):
            if is_bare(e) or fq(e) in ("/" + ODOM1_NODE, "/" + CLIENT_NODE):
                out.append("item 7: a publisher on %s of %s: the server, /%s and /%s publish no transform; only /%s publishes"
                           " map to base_link" % (topic, name_of(e), ODOM1_NODE, CLIENT_NODE, CSP_NODE))
    return out


def attach_settings(capture: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The settings of the take's first world settings read when that read is at attach, else None."""
    reads = capture.get("world_settings")
    first = reads[0] if isinstance(reads, list) and reads and isinstance(reads[0], dict) else {}
    settings = first.get("settings") if first.get("at") == "attach" else None
    return settings if isinstance(settings, dict) else None


def take_problems(capture: Dict[str, Any]) -> List[str]:
    """Item 5's second source, the take as follow10.py wrote it (capture.json): every reason it does not show the server's
    flattening under the tie, each without its item number."""
    out: List[str] = []
    if capture.get("refused"):
        out.append("the take was refused by follow10.py: %s" % capture["refused"])
    settings = attach_settings(capture)
    if settings is None:
        out.append("the take holds no world settings read at attach first")
    else:
        sync: Any = settings.get("synchronous_mode")
        fd: Any = settings.get("fixed_delta_seconds")
        good = isinstance(fd, (int, float)) and not isinstance(fd, bool) and math.isfinite(float(fd))
        if sync is not True or not good or not abs(float(fd) - _CLIENT.STEP_S) <= STEP_TOL:
            out.append("the world settings read at attach (synchronous_mode %r, fixed_delta_seconds %r) are not synchronous at %r s"
                       % (sync, fd, _CLIENT.STEP_S))
    phys = capture.get("physics_read")
    curve = phys.get("steering_curve") if isinstance(phys, dict) else None
    problem = _CLIENT.curve_problem(curve)
    if problem is not None:
        out.append("the take's steering curve read whole: %s" % problem)
    return out


def read_graph(node: Any) -> Graph:
    """The graph as judge takes it, from an rclpy node: every topic's publishers and subscriptions (topics with none left
    out) and the nodes."""
    def eps(infos: Any) -> Endpoints:
        return [{"node": str(i.node_name), "namespace": str(i.node_namespace), "type": str(i.topic_type)} for i in infos]
    pubs: Dict[str, Endpoints] = {}
    subs: Dict[str, Endpoints] = {}
    for topic, _types in node.get_topic_names_and_types():
        p, s = eps(node.get_publishers_info_by_topic(topic)), eps(node.get_subscriptions_info_by_topic(topic))
        if p:
            pubs[topic] = p
        if s:
            subs[topic] = s
    return {"publishers": pubs, "subscriptions": subs, "nodes": [[str(n), str(ns)] for n, ns in node.get_node_names_and_namespaces()]}


def _refuse(why: str) -> int:
    print("pubcheck10: refused: %s" % why, file=sys.stderr, flush=True)
    return 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="pubcheck10.py", description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("--log", type=Path, help="`docker logs` of the client (client10.py) as text (item 5)")
    ap.add_argument("--capture", type=Path, help="a take's capture.json as follow10.py writes it when the take ends"
                    " (the read after the last drive is made without it)")
    ap.add_argument("--settle-s", type=float, default=SETTLE_S, help="seconds of discovery before the graph is read")
    ap.add_argument("--out", type=Path, help="also write the JSON record here")
    a = ap.parse_args(argv)
    if a.log is None:
        return _refuse("--log is needed (the client's log, item 5)")
    try:
        log_text = a.log.read_text(encoding="utf-8", errors="replace")
        capture = json.loads(a.capture.read_text(encoding="utf-8")) if a.capture is not None else None
    except (OSError, ValueError) as err:
        return _refuse("the log or the take cannot be read: %s" % err)
    if a.capture is not None and not isinstance(capture, dict):      # a list, a number, a string, or null (which reads as no take)
        return _refuse("the take is not a JSON object")
    try:
        import rclpy
        from rclpy.node import Node
    except ImportError as err:
        return _refuse("rclpy cannot be imported: %s" % err)
    try:
        rclpy.init(args=sys.argv[:1])
        try:
            node = Node(NODE_NAME, start_parameter_services=False, use_global_arguments=False)
            try:
                end = time.monotonic() + max(0.0, a.settle_s)
                while time.monotonic() < end:
                    rclpy.spin_once(node, timeout_sec=0.1)
                graph = read_graph(node)
            finally:
                node.destroy_node()
        finally:
            rclpy.try_shutdown()
    except Exception as err:  # noqa: BLE001 - no item was judged: a refusal, never the 1 of a failed item
        return _refuse("rclpy could not start or the graph could not be read: %s: %s" % (type(err).__name__, err))
    problems = judge(graph, log_text, capture)
    for p in problems:
        print(p, flush=True)
    record = {"format": 1, "ok": not problems, "problems": problems, "arm": "A",
              "one_publisher": {t: [name_of(e) for e in graph["publishers"].get(t, [])] for t, _w in ONE_PUBLISHER + ((OBJECTS_TOPIC, None),)},
              "tf_publishers": [name_of(e) for e in graph["publishers"].get(TF_TOPIC, [])],
              "tf_static_publishers": [name_of(e) for e in graph["publishers"].get(TF_STATIC_TOPIC, [])],
              "nodes": len(graph["nodes"]), "capture_judged": capture is not None,
              "take_attach_settings": attach_settings(capture) if capture is not None else None}
    text = json.dumps(record, sort_keys=True)
    print(text, flush=True)
    if a.out is not None:
        try:
            a.out.write_text(text + "\n", encoding="utf-8")
        except OSError as err:
            return _refuse("the record cannot be written: %s" % err)
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
