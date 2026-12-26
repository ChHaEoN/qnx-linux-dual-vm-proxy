#!/usr/bin/env python3
"""scenepeer.py -- the other side of the two nodes' tests (tests/test_sdv_scenenode.py): an rclpy process in a container of
their image, in one run's own network namespace, mounted read-only. It publishes made-up messages on the scene node's seven
topics and the drive node's four, takes the scene node's datagrams and reads the graph, all by commands.

A command is a JSON line on stdin, and its answer a line {"done": OP, ...} on stdout, in order. Between them comes a line
{"at": ADDRESS, "hex": DATAGRAM} for each datagram taken. The end of stdin ends it.

    {"op": "listen", "address": A}                 take the datagrams to A, port 7194
    {"op": "publish", "line": L, "every": S}       publish L once, and again every S seconds when S is there, in place of
                                                   what its topic repeated before; L is a line of the recording's form
                                                   (sdv/cpp/scene/README.md, sdv/cpp/drivestate/README.md) without its t
    {"op": "broken", "line": L, "cut": N, "put": [K, HEX]}
                                                   publish L's CDR with its last N bytes missing and, when "put" is there,
                                                   HEX written over the bytes from K on
    {"op": "stop", "type": T}                      take the publisher of T's topic away
    {"op": "delivered", "type": T, "within": S}    wait until a subscription of T's topic has acknowledged what was published
    {"op": "graph", "node": NAME}                  the node's endpoints and services, and the subscriptions' QoS
    {"op": "offers", "topic": NAME}                the publishers of a topic and their QoS

A line may hold more than the recording's: a pose "quat" [x, y, z, w] in place of its yaw, an object an eighth member (its
shape's type), and a path, an object list or a route "count" N in place of its list: N made-up entries. Every field the node
does not read is filled with something else than what it should take (a second class, the lanes beside the preferred one,
a sideways speed), so a wrong field shows. The publishers offer what Autoware's offer: RELIABLE, KEEP_LAST 1, and
TRANSIENT_LOCAL for the route and its state, the operation mode and the MRM state, VOLATILE for the rest; the heartbeat
BEST_EFFORT.

Does not demonstrate: anything Autoware publishes; every value is made up.
"""
from __future__ import annotations

import json
import math
import socket
import sys
import threading
import time
from typing import Any, Callable, Dict, Tuple

PORT = 7194
TOPICS = {"pose": "/localization/kinematic_state", "route": "/planning/mission_planning/route", "route_state": "/api/routing/state",
          "remaining": "/planning/mission_remaining_distance_time", "path": "/planning/trajectory",
          "objects": "/perception/object_recognition/detection/objects", "clock": "/clock", "heartbeat": "/api/system/heartbeat",
          "mode": "/api/operation_mode/state", "mrm": "/api/fail_safe/mrm_state",
          "control": "/vehicle/status/control_mode"}
LATCHED = ("route", "route_state", "mode", "mrm")
_out = threading.Lock()


def out(obj: Dict[str, Any]) -> None:
    with _out:
        sys.stdout.write(json.dumps(obj) + "\n")
        sys.stdout.flush()


def number(v: Any) -> float:
    return float(v)                                      # "nan", "inf" and "-inf" are words of the form


def turn(q: Any, line: Dict[str, Any], yaw: float) -> None:
    if "quat" in line:
        q.x, q.y, q.z, q.w = (float(v) for v in line["quat"])
    else:
        q.x, q.y, q.z, q.w = 0.0, 0.0, math.sin(yaw / 2), math.cos(yaw / 2)


def pose_msg(line: Dict[str, Any]) -> Any:
    from nav_msgs.msg import Odometry
    m = Odometry()
    m.header.frame_id, m.child_frame_id = line["frame"], "base_link"
    m.header.stamp.sec = 7                               # simulated time: never an age
    m.pose.pose.position.x, m.pose.pose.position.y, m.pose.pose.position.z = number(line["x"]), number(line["y"]), 5.0
    turn(m.pose.pose.orientation, line, number(line["yaw"]))
    m.twist.twist.linear.x, m.twist.twist.linear.y = number(line["speed"]), 3.0
    m.twist.twist.angular.z, m.twist.twist.angular.x = number(line["yaw_rate"]), 4.0
    return m


def route_msg(line: Dict[str, Any]) -> Any:
    from autoware_planning_msgs.msg import LaneletPrimitive, LaneletRoute, LaneletSegment
    m = LaneletRoute()
    m.header.frame_id = line["frame"]
    m.header.stamp.sec, m.header.stamp.nanosec = line.get("stamp", (3, 4))
    m.uuid.uuid = list(bytes.fromhex(line["uuid"]))
    for lane in range(1, line["count"] + 1) if "count" in line else line["lanes"]:
        beside = LaneletPrimitive(id=lane + 900, primitive_type="lane")
        wanted = LaneletPrimitive(id=lane, primitive_type="lane")
        m.segments.append(LaneletSegment(preferred_primitive=wanted, primitives=[beside, wanted]))
    m.goal_pose.position.x, m.goal_pose.position.y = (number(v) for v in line["goal"])
    m.start_pose.position.x = -77.0
    return m


def route_state_msg(line: Dict[str, Any]) -> Any:
    from autoware_adapi_v1_msgs.msg import RouteState
    return RouteState(state=line["state"])


def path_msg(line: Dict[str, Any]) -> Any:
    from autoware_planning_msgs.msg import Trajectory, TrajectoryPoint
    m = Trajectory()
    m.header.frame_id = line["frame"]
    for x, y in ((0.5 * i, 0.0) for i in range(line["count"])) if "count" in line else line["points"]:
        p = TrajectoryPoint()
        p.pose.position.x, p.pose.position.y, p.pose.position.z = number(x), number(y), 9.0
        m.points.append(p)
    return m


def objects_msg(line: Dict[str, Any]) -> Any:
    from autoware_perception_msgs.msg import DetectedObject, DetectedObjects, ObjectClassification
    m = DetectedObjects()
    m.header.frame_id = line["frame"]
    for o in ([1, 60.0, 0.0, 0.0, 4.0, 2.0, 1.5] for _ in range(line["count"])) if "count" in line else line["objects"]:
        d = DetectedObject(existence_probability=1.0)
        d.classification = [ObjectClassification(label=7, probability=0.2), ObjectClassification(label=o[0], probability=0.7),
                            ObjectClassification(label=3, probability=0.1)]
        p = d.kinematics.pose_with_covariance.pose
        p.position.x, p.position.y, p.position.z = number(o[1]), number(o[2]), 8.0
        turn(p.orientation, {}, number(o[3]))
        d.shape.dimensions.x, d.shape.dimensions.y, d.shape.dimensions.z = (number(v) for v in o[4:7])
        d.shape.type = o[7] if len(o) > 7 else 0
        m.objects.append(d)
    return m


def remaining_msg(line: Dict[str, Any]) -> Any:
    from autoware_internal_msgs.msg import MissionRemainingDistanceTime
    return MissionRemainingDistanceTime(remaining_distance=number(line["distance"]), remaining_time=number(line["time"]))


def clock_msg(line: Dict[str, Any]) -> Any:
    """The line's rate times this host's monotonic clock, read again at each repeat."""
    from rosgraph_msgs.msg import Clock
    m = Clock()
    m.clock.sec, m.clock.nanosec = divmod(int(time.monotonic_ns() * line["rate"]), 10**9)
    return m


def heartbeat_msg(_line: Dict[str, Any]) -> Any:
    from autoware_adapi_v1_msgs.msg import Heartbeat
    return Heartbeat(seq=5)


def mode_msg(line: Dict[str, Any]) -> Any:
    from autoware_adapi_v1_msgs.msg import OperationModeState
    return OperationModeState(mode=line["mode"], is_autoware_control_enabled=line["control"], is_in_transition=line["transition"],
                              is_autonomous_mode_available=not line["control"], is_stop_mode_available=not line["transition"])


def mrm_msg(line: Dict[str, Any]) -> Any:
    from autoware_adapi_v1_msgs.msg import MrmState
    return MrmState(state=line["state"], behavior=7)


def control_msg(line: Dict[str, Any]) -> Any:
    from autoware_vehicle_msgs.msg import ControlModeReport
    return ControlModeReport(mode=line["report"])


MAKE: Dict[str, Callable[[Dict[str, Any]], Any]] = {
    "pose": pose_msg, "route": route_msg, "route_state": route_state_msg, "path": path_msg, "objects": objects_msg,
    "remaining": remaining_msg, "clock": clock_msg, "heartbeat": heartbeat_msg, "mode": mode_msg, "mrm": mrm_msg, "control": control_msg}


def qos_of(info: Any) -> Dict[str, Any]:
    q = info.qos_profile
    return {"node": info.node_name, "type": info.topic_type, "reliability": q.reliability.name, "durability": q.durability.name}


class Peer:
    def __init__(self, node: Any) -> None:
        self.node = node
        self.lock = threading.Lock()                     # the publishers and what they repeat
        self.publishers: Dict[str, Any] = {}
        self.repeats: Dict[str, Tuple[Callable[[], bytes], float, float]] = {}   # by kind: makes the CDR, the period, the next time

    def publisher(self, kind: str, msg: Any) -> Any:
        from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
        if kind not in self.publishers:
            durability = DurabilityPolicy.TRANSIENT_LOCAL if kind in LATCHED else DurabilityPolicy.VOLATILE
            self.publishers[kind] = self.node.create_publisher(type(msg), TOPICS[kind], QoSProfile(
                depth=1, history=HistoryPolicy.KEEP_LAST, durability=durability,
                reliability=ReliabilityPolicy.BEST_EFFORT if kind == "heartbeat" else ReliabilityPolicy.RELIABLE))
        return self.publishers[kind]

    def repeat(self) -> None:
        while True:
            now = time.monotonic()
            with self.lock:
                for kind, (make, period, due) in list(self.repeats.items()):
                    if now >= due:
                        self.publishers[kind].publish(make())
                        self.repeats[kind] = (make, period, now + period)
            time.sleep(0.01)

    def publish(self, c: Dict[str, Any]) -> Dict[str, Any]:
        from rclpy.serialization import serialize_message
        kind = c["line"]["type"]
        msg = MAKE[kind](c["line"])
        cdr = serialize_message(msg)
        if c["op"] == "broken":
            cdr = cdr[:len(cdr) - c["cut"]]
            if "put" in c:
                at, put = c["put"][0], bytes.fromhex(c["put"][1])
                cdr = cdr[:at] + put + cdr[at + len(put):]
        with self.lock:
            self.publisher(kind, msg).publish(cdr)
            if c["op"] == "publish":
                self.repeats.pop(kind, None)
                if "every" in c:
                    # a clock runs on between its repeats; every other message is the same one again
                    again = (lambda: serialize_message(MAKE[kind](c["line"]))) if kind == "clock" else (lambda: cdr)
                    self.repeats[kind] = (again, c["every"], time.monotonic() + c["every"])
        return {"bytes": len(cdr)}

    def stop(self, c: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            self.repeats.pop(c["type"], None)
            self.node.destroy_publisher(self.publishers.pop(c["type"]))
        return {}

    def delivered(self, c: Dict[str, Any]) -> Dict[str, Any]:
        from rclpy.duration import Duration
        pub, end = self.publishers[c["type"]], time.monotonic() + c["within"]
        while pub.get_subscription_count() == 0 and time.monotonic() < end:
            time.sleep(0.02)
        return {"delivered": pub.get_subscription_count() > 0 and pub.wait_for_all_acked(Duration(seconds=c["within"]))}

    def graph(self, c: Dict[str, Any]) -> Dict[str, Any]:
        n, name = self.node, c["node"]
        if (name, "/") not in n.get_node_names_and_namespaces():
            return {"seen": False}
        subs = dict(n.get_subscriber_names_and_types_by_node(name, "/"))
        infos = {t: [qos_of(i) for i in n.get_subscriptions_info_by_topic(t) if i.node_name == name] for t in subs}
        return {"seen": True, "subscriptions": infos, "publishers": dict(n.get_publisher_names_and_types_by_node(name, "/")),
                "services": dict(n.get_service_names_and_types_by_node(name, "/")),
                "clients": dict(n.get_client_names_and_types_by_node(name, "/"))}

    def offers(self, c: Dict[str, Any]) -> Dict[str, Any]:
        return {"publishers": [qos_of(i) for i in self.node.get_publishers_info_by_topic(c["topic"])]}

    @staticmethod
    def listen(c: Dict[str, Any]) -> Dict[str, Any]:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 22)
        s.bind((c["address"], PORT))

        def take() -> None:
            while True:
                out({"at": c["address"], "hex": s.recv(65536).hex()})
        threading.Thread(target=take, daemon=True).start()
        return {}


def main() -> int:
    import rclpy
    from rclpy.node import Node
    rclpy.init(args=["scenepeer"])
    peer = Peer(Node("sdv_scene_peer", start_parameter_services=False, enable_rosout=False))
    threading.Thread(target=peer.repeat, daemon=True).start()
    ops: Dict[str, Callable[[Dict[str, Any]], Dict[str, Any]]] = {
        "listen": peer.listen, "publish": peer.publish, "broken": peer.publish, "stop": peer.stop, "delivered": peer.delivered,
        "graph": peer.graph, "offers": peer.offers}
    out({"done": "start"})
    for text in sys.stdin:
        c = json.loads(text)
        out(dict(ops[c["op"]](c), done=c["op"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
