#!/usr/bin/env python3
"""odom1_10.py -- arm A of CARLA 1.0's native path: one kinematic state per stamp on /localization/kinematic_state, from
the e2e glue's carla_state_publisher, which publishes two (sdv/carla10; SDV Phase 9's CARLA 1.0 switch; arm A). An
rclpy node, started by launch/sdv_state10.launch.py beside the glue's two nodes, mounted read-only from the export.

The switch's specification, its 3.2 and 3.3 (the project's local design notes; not in this tree).

THE DEFECT. carla_state_publisher (the Autoware image's own) publishes an Odometry on each pose arrival and on each twist
arrival: the message's stamp is the pose's, its twist the newest it holds. So most stamps get two messages, and on moving
stamps whose twists differ the first of a stamp mostly carries its own twist and the later one the next stamp's, one tick
late (the probes' reading, as names). twist2accel then sees a velocity step with no time step, and every reader of the
kinematic state sees both messages.

THE RULE (by value, not by order). launch/sdv_state10.launch.py remaps carla_state_publisher's odometry to PRIVATE. This
node also takes the velocity converter's twist on TWIST, one per tick, stamped with the tick. A stamp is complete as soon as
both are held: the converter's twist of that stamp, and a PRIVATE message of that stamp whose twist equals it exactly
(carla_state_publisher copies the converter's twist, so the values are the same bytes; all six components are compared). The
first such message held is then republished on OUT unchanged (header, child frame, pose, twist and both covariances), once;
nothing of a stamp at or before it is published again: a later message of that stamp, or of an older one, is counted (late)
and dropped. A stamp that never completes before a newer one does is counted (skipped). Whichever input arrives last
triggers the publish, in its own callback. What is held is bounded to the KEEP newest stamps of each input (a design value:
ten seconds at the step). The state launch is started fresh with each server: a server started again restarts its clock,
and under a node kept up every odometry would then be late and dropped. An odometry stamped more than FALLBACK_NS before
the last published stamp is counted (fell_back) and still dropped, and the first one is said on stderr, once.

The node publishes no transform: map to base_link stays with carla_state_publisher (its publish_tf default). It sets no sim
time: stamps are copied, and the node's clock is used for nothing. QoS: PRIVATE and TWIST taken RELIABLE VOLATILE depth
IN_DEPTH; OUT published RELIABLE VOLATILE depth OUT_DEPTH, carla_state_publisher's own depth. No parameter, no argument. It
ends when rclpy's handlers end the spin (SIGINT or SIGTERM from the launch), printing its counts as one JSON line; exit 0,
or 2 when rclpy or the message packages cannot be imported or started. The rule is the class OnePerStamp, free of ROS.

DOES NOT SHOW: that carla_state_publisher behaves on a run as the tests' stand-ins do, that the converter's twist is the
kinematic state's right twist (it is the velocity report's point's, not base_link's), or any delay
it adds (a probe reading, never a figure here).
"""
from __future__ import annotations

import json
import sys
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

NODE_NAME = "sdv_odom1"
PRIVATE = "/sdv/carla10/carla_state_publisher/odometry"
TWIST = "/sensing/vehicle_velocity_converter/twist_with_covariance"
OUT = "/localization/kinematic_state"
IN_DEPTH = 50
OUT_DEPTH = 10
KEEP = 200
FALLBACK_NS = 10_000_000_000      # a design value: no message of a live run arrives ten seconds late; a new server's clock does

Twist6 = Tuple[float, float, float, float, float, float]


def stamp_ns(stamp: Any) -> int:
    """A builtin_interfaces Time as integer nanoseconds."""
    return int(stamp.sec) * 1_000_000_000 + int(stamp.nanosec)


def twist_value(twist: Any) -> Twist6:
    """A geometry_msgs Twist's six components, the value the rule compares."""
    lin, ang = twist.linear, twist.angular
    return (float(lin.x), float(lin.y), float(lin.z), float(ang.x), float(ang.y), float(ang.z))


class OnePerStamp:
    """The rule, free of ROS: feed odometries and twists keyed by their stamp; publish(msg) is called at most once per
    stamp, in rising stamp order, with the first odometry of the stamp whose twist equals the stamp's twist."""

    def __init__(self, publish: Callable[[Any], None]) -> None:
        self.publish = publish
        self.twists: Dict[int, Twist6] = {}
        self.held: Dict[int, List[Tuple[Twist6, Any]]] = {}
        self.last = -1
        self.published = 0
        self.late = 0
        self.skipped = 0
        self.odometries = 0
        self.twists_in = 0
        self.fell_back = 0

    def _trim(self) -> None:
        for d in (self.twists, self.held):
            if len(d) > KEEP:
                for k in sorted(d)[:len(d) - KEEP]:
                    del d[k]

    def twist(self, k: int, value: Twist6) -> None:
        self.twists_in += 1
        self.twists[k] = value
        self._complete(k)
        self._trim()

    def odometry(self, k: int, value: Twist6, msg: Any) -> None:
        self.odometries += 1
        if k <= self.last:
            self.late += 1
            if self.last - k > FALLBACK_NS:
                self.fell_back += 1
                if self.fell_back == 1:
                    print("odom1_10: the stamps fell back: an odometry stamped %d ns, %d ns before the last published one (a new"
                          " server under this launch?); every one at or before that stamp is dropped" % (k, self.last - k),
                          file=sys.stderr, flush=True)
            return
        self.held.setdefault(k, []).append((value, msg))
        self._complete(k)
        self._trim()

    def _complete(self, k: int) -> None:
        if k not in self.twists or k not in self.held:      # nothing at or before the last published stamp is ever held
            return
        want = self.twists[k]
        for value, msg in self.held[k]:
            if value == want:
                self.skipped += len([s for s in self.held if self.last < s < k])
                self.publish(msg)
                self.published += 1
                self.last = k
                for s in [s for s in self.held if s <= k]:
                    del self.held[s]
                for s in [s for s in self.twists if s <= k]:
                    del self.twists[s]
                return

    def summary(self) -> Dict[str, int]:
        return {"published": self.published, "odometries_in": self.odometries, "twists_in": self.twists_in,
                "late_dropped": self.late, "stamps_skipped": self.skipped, "held_at_end": len(self.held), "fell_back": self.fell_back}


def main(argv: Optional[Sequence[str]] = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if list(argv):
        print("odom1_10: refused: no argument is taken (%r)" % (list(argv),), file=sys.stderr, flush=True)
        return 2
    try:
        import rclpy
        from geometry_msgs.msg import TwistWithCovarianceStamped
        from nav_msgs.msg import Odometry
        from rclpy.executors import ExternalShutdownException
        from rclpy.node import Node
        from rclpy.qos import DurabilityPolicy, HistoryPolicy, QoSProfile, ReliabilityPolicy
    except ImportError as err:
        print("odom1_10: refused: rclpy or the message packages cannot be imported: %s" % err, file=sys.stderr, flush=True)
        return 2
    try:
        rclpy.init(args=sys.argv[:1])
    except Exception as err:  # noqa: BLE001 - nothing has started: a refusal
        print("odom1_10: refused: rclpy cannot start: %s: %s" % (type(err).__name__, err), file=sys.stderr, flush=True)
        return 2

    def qos(depth: int) -> Any:
        return QoSProfile(depth=depth, history=HistoryPolicy.KEEP_LAST, reliability=ReliabilityPolicy.RELIABLE,
                          durability=DurabilityPolicy.VOLATILE)

    node = Node(NODE_NAME, start_parameter_services=False, use_global_arguments=False)
    pub = node.create_publisher(Odometry, OUT, qos(OUT_DEPTH))
    rule = OnePerStamp(pub.publish)
    node.create_subscription(Odometry, PRIVATE, lambda m: rule.odometry(stamp_ns(m.header.stamp), twist_value(m.twist.twist), m),
                             qos(IN_DEPTH))
    node.create_subscription(TwistWithCovarianceStamped, TWIST, lambda m: rule.twist(stamp_ns(m.header.stamp), twist_value(m.twist.twist)),
                             qos(IN_DEPTH))
    print("odom1_10: up: %s and %s -> %s, one per stamp" % (PRIVATE, TWIST, OUT), flush=True)
    try:
        rclpy.spin(node)
    except (KeyboardInterrupt, ExternalShutdownException):
        pass
    finally:
        print("odom1_10: end: %s" % json.dumps(rule.summary(), sort_keys=True), flush=True)
        node.destroy_node()
        rclpy.try_shutdown()
    return 0


if __name__ == "__main__":
    sys.exit(main())
