"""fake_ros10.py -- stand-ins for rclpy, the message packages and ROS's launch, for the 1.0 path's vehicle-side tests
(sdv/carla10: client10.py, odom1_10.py, pubcheck10.py, launch/sdv_state10.launch.py).

No ROS runs in any test. install() puts modules into sys.modules (through pytest's monkeypatch, so they go again after the
test): rclpy, rclpy.node, rclpy.qos, rclpy.signals and rclpy.executors; geometry_msgs.msg, nav_msgs.msg and
autoware_perception_msgs.msg. Each message is a class with __slots__ holding the real message's field names, so a field the
code under test misspells raises AttributeError here as it would in ROS; the constants are the real messages' names with
their real values (autoware_perception_msgs 's ObjectClassification, DetectedObjectKinematics and Shape).

THE GRAPH OF THE STAND-IN (this file's own): a Node records its name and keywords, its publishers (each with the messages
published, in order) and its subscriptions (each with its callback and QoS). Messages reach a subscription only through
spin_once: Ros.deliver(topic, msg, at=N) queues one, and each spin_once hands the oldest queued message whose `at` is not
after `now()` (a test's own counter, the fake world's tick count for client10) to every subscription on its topic, one
message per call. rclpy.spin delivers every queued message in order and then raises ExternalShutdownException, as a
SIGTERM ends a real spin. install_launch() puts launch, launch.actions and launch_ros.actions in, whose actions keep their
keyword arguments.

Every value here is this file's own; none is a measurement.
"""
from __future__ import annotations

import enum
import types
from typing import Any, Callable, Dict, List, Optional, Tuple


class Time:
    __slots__ = ("sec", "nanosec")

    def __init__(self) -> None:
        self.sec, self.nanosec = 0, 0


class Header:
    __slots__ = ("stamp", "frame_id")

    def __init__(self) -> None:
        self.stamp, self.frame_id = Time(), ""


class Point:
    __slots__ = ("x", "y", "z")

    def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
        self.x, self.y, self.z = x, y, z


class Vector3(Point):
    __slots__ = ()


class Quaternion:
    __slots__ = ("x", "y", "z", "w")

    def __init__(self, x: float = 0.0, y: float = 0.0, z: float = 0.0, w: float = 1.0) -> None:
        self.x, self.y, self.z, self.w = x, y, z, w


class Pose:
    __slots__ = ("position", "orientation")

    def __init__(self) -> None:
        self.position, self.orientation = Point(), Quaternion()


class PoseWithCovariance:
    __slots__ = ("pose", "covariance")

    def __init__(self) -> None:
        self.pose, self.covariance = Pose(), [0.0] * 36


class PoseWithCovarianceStamped:
    __slots__ = ("header", "pose")

    def __init__(self) -> None:
        self.header, self.pose = Header(), PoseWithCovariance()


class Twist:
    __slots__ = ("linear", "angular")

    def __init__(self) -> None:
        self.linear, self.angular = Vector3(), Vector3()


class TwistWithCovariance:
    __slots__ = ("twist", "covariance")

    def __init__(self) -> None:
        self.twist, self.covariance = Twist(), [0.0] * 36


class TwistWithCovarianceStamped:
    __slots__ = ("header", "twist")

    def __init__(self) -> None:
        self.header, self.twist = Header(), TwistWithCovariance()


class Polygon:
    __slots__ = ("points",)

    def __init__(self) -> None:
        self.points: List[Any] = []


class Odometry:
    __slots__ = ("header", "child_frame_id", "pose", "twist")

    def __init__(self) -> None:
        self.header, self.child_frame_id, self.pose, self.twist = Header(), "", PoseWithCovariance(), TwistWithCovariance()


class ObjectClassification:
    __slots__ = ("label", "probability")
    UNKNOWN, CAR, TRUCK, BUS, TRAILER, MOTORCYCLE, BICYCLE, PEDESTRIAN = 0, 1, 2, 3, 4, 5, 6, 7

    def __init__(self) -> None:
        self.label, self.probability = 0, 0.0


class DetectedObjectKinematics:
    __slots__ = ("pose_with_covariance", "has_position_covariance", "orientation_availability", "twist_with_covariance",
                 "has_twist", "has_twist_covariance")
    UNAVAILABLE, SIGN_UNKNOWN, AVAILABLE = 0, 1, 2

    def __init__(self) -> None:
        self.pose_with_covariance, self.has_position_covariance = PoseWithCovariance(), False
        self.orientation_availability, self.twist_with_covariance = 0, TwistWithCovariance()
        self.has_twist, self.has_twist_covariance = False, False


class Shape:
    __slots__ = ("type", "footprint", "dimensions")
    BOUNDING_BOX, CYLINDER, POLYGON = 0, 1, 2

    def __init__(self) -> None:
        self.type, self.footprint, self.dimensions = 0, Polygon(), Vector3()


class DetectedObject:
    __slots__ = ("existence_probability", "classification", "kinematics", "shape")

    def __init__(self) -> None:
        self.existence_probability = 0.0
        self.classification: List[ObjectClassification] = []
        self.kinematics, self.shape = DetectedObjectKinematics(), Shape()


class DetectedObjects:
    __slots__ = ("header", "objects")

    def __init__(self) -> None:
        self.header = Header()
        self.objects: List[DetectedObject] = []


class ReliabilityPolicy(enum.Enum):
    RELIABLE = 1
    BEST_EFFORT = 2


class DurabilityPolicy(enum.Enum):
    TRANSIENT_LOCAL = 1
    VOLATILE = 2


class HistoryPolicy(enum.Enum):
    KEEP_LAST = 1
    KEEP_ALL = 2


class QoSProfile:
    def __init__(self, **kw: Any) -> None:
        self.kw = dict(kw)
        self.depth = kw.get("depth")
        self.reliability, self.durability, self.history = kw.get("reliability"), kw.get("durability"), kw.get("history")


class SignalHandlerOptions(enum.Enum):
    NO = 0
    SIGINT = 1
    SIGTERM = 2
    ALL = 3


class ExternalShutdownException(Exception):
    pass


class Publisher:
    def __init__(self, msg_type: Any, topic: str, qos: Any) -> None:
        self.msg_type, self.topic, self.qos = msg_type, topic, qos
        self.published: List[Any] = []

    def publish(self, msg: Any) -> None:
        if not isinstance(msg, self.msg_type):
            raise TypeError("fake: %s published on a %s publisher" % (type(msg).__name__, self.msg_type.__name__))
        self.published.append(msg)


class Subscription:
    def __init__(self, msg_type: Any, topic: str, callback: Callable[[Any], None], qos: Any) -> None:
        self.msg_type, self.topic, self.callback, self.qos = msg_type, topic, callback, qos


class Ros:
    """What the stand-in recorded: rclpy's init arguments, the nodes made, the shutdowns, and the queue spin_once delivers."""

    def __init__(self, now: Optional[Callable[[], int]] = None) -> None:
        self.now = now or (lambda: 0)
        self.init_calls: List[Dict[str, Any]] = []
        self.nodes: List["NodeStandIn"] = []
        self.shutdowns = 0
        self.spins = 0
        self.queue: List[Tuple[int, str, Any]] = []
        self.init_fails: Optional[Exception] = None

    def deliver(self, topic: str, msg: Any, at: int = 0) -> None:
        self.queue.append((at, topic, msg))

    def node(self, name: str) -> "NodeStandIn":
        (n,) = [x for x in self.nodes if x.name == name]
        return n

    def spin_one(self) -> bool:
        for i, (at, topic, msg) in enumerate(self.queue):
            if at <= self.now():
                del self.queue[i]
                for n in self.nodes:
                    if n.destroyed:
                        continue
                    for s in n.subscriptions:
                        if s.topic == topic:
                            s.callback(msg)
                return True
        return False


class NodeStandIn:
    def __init__(self, ros: Ros, name: str, **kw: Any) -> None:
        self.ros, self.name, self.kw = ros, name, kw
        self.publishers: List[Publisher] = []
        self.subscriptions: List[Subscription] = []
        self.destroyed = False
        ros.nodes.append(self)

    def create_publisher(self, msg_type: Any, topic: str, qos: Any) -> Publisher:
        p = Publisher(msg_type, topic, qos)
        self.publishers.append(p)
        return p

    def create_subscription(self, msg_type: Any, topic: str, callback: Callable[[Any], None], qos: Any) -> Subscription:
        s = Subscription(msg_type, topic, callback, qos)
        self.subscriptions.append(s)
        return s

    def get_name(self) -> str:
        return self.name

    def publisher(self, topic: str) -> Publisher:
        (p,) = [x for x in self.publishers if x.topic == topic]
        return p

    def destroy_node(self) -> None:
        self.destroyed = True


def _module(name: str, **attrs: Any) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def install(monkeypatch: Any, now: Optional[Callable[[], int]] = None) -> Ros:
    """rclpy and the three message packages as stand-ins in sys.modules; returns the recorder."""
    ros = Ros(now)

    def init(args: Any = None, **kw: Any) -> None:
        ros.init_calls.append(dict(kw, args=args))
        if ros.init_fails is not None:
            raise ros.init_fails

    def try_shutdown(**kw: Any) -> None:
        ros.shutdowns += 1

    def spin_once(node: Any, timeout_sec: Optional[float] = None, **kw: Any) -> None:
        ros.spins += 1
        ros.spin_one()

    def spin(node: Any, **kw: Any) -> None:
        while ros.spin_one():
            pass
        raise ExternalShutdownException()

    class Node(NodeStandIn):
        def __init__(self, name: str, **kw: Any) -> None:
            NodeStandIn.__init__(self, ros, name, **kw)

    rclpy = _module("rclpy", init=init, try_shutdown=try_shutdown, shutdown=try_shutdown, spin_once=spin_once, spin=spin)
    mods = {
        "rclpy": rclpy,
        "rclpy.node": _module("rclpy.node", Node=Node),
        "rclpy.qos": _module("rclpy.qos", QoSProfile=QoSProfile, ReliabilityPolicy=ReliabilityPolicy, DurabilityPolicy=DurabilityPolicy,
                             HistoryPolicy=HistoryPolicy),
        "rclpy.signals": _module("rclpy.signals", SignalHandlerOptions=SignalHandlerOptions),
        "rclpy.executors": _module("rclpy.executors", ExternalShutdownException=ExternalShutdownException),
        "geometry_msgs": _module("geometry_msgs"),
        "geometry_msgs.msg": _module("geometry_msgs.msg", Point=Point, Quaternion=Quaternion, Pose=Pose, Vector3=Vector3,
                                     PoseWithCovariance=PoseWithCovariance, PoseWithCovarianceStamped=PoseWithCovarianceStamped,
                                     Twist=Twist, TwistWithCovariance=TwistWithCovariance,
                                     TwistWithCovarianceStamped=TwistWithCovarianceStamped, Polygon=Polygon),
        "nav_msgs": _module("nav_msgs"),
        "nav_msgs.msg": _module("nav_msgs.msg", Odometry=Odometry),
        "autoware_perception_msgs": _module("autoware_perception_msgs"),
        "autoware_perception_msgs.msg": _module("autoware_perception_msgs.msg", DetectedObjects=DetectedObjects,
                                                DetectedObject=DetectedObject, DetectedObjectKinematics=DetectedObjectKinematics,
                                                ObjectClassification=ObjectClassification, Shape=Shape),
    }
    rclpy.node, rclpy.qos = mods["rclpy.node"], mods["rclpy.qos"]          # type: ignore[attr-defined]
    rclpy.signals, rclpy.executors = mods["rclpy.signals"], mods["rclpy.executors"]   # type: ignore[attr-defined]
    for name, mod in mods.items():
        monkeypatch.setitem(__import__("sys").modules, name, mod)
    return ros


class LaunchRecord:
    """The launch description install_launch's stand-ins built: each action as (kind, keywords), in order."""

    def __init__(self) -> None:
        self.actions: List[Tuple[str, Dict[str, Any]]] = []


def install_launch(monkeypatch: Any) -> LaunchRecord:
    rec = LaunchRecord()

    class LaunchDescription:
        def __init__(self, entities: Any = None) -> None:
            self.entities = list(entities or [])

    class _Action:
        KIND = ""

        def __init__(self, **kw: Any) -> None:
            self.kw = kw
            rec.actions.append((self.KIND, kw))

    class NodeAction(_Action):
        KIND = "Node"

    class ExecuteProcess(_Action):
        KIND = "ExecuteProcess"

    class DeclareLaunchArgument(_Action):
        KIND = "DeclareLaunchArgument"

    launch = _module("launch", LaunchDescription=LaunchDescription)
    actions = _module("launch.actions", ExecuteProcess=ExecuteProcess, DeclareLaunchArgument=DeclareLaunchArgument)
    launch.actions = actions                 # type: ignore[attr-defined]
    ros_actions = _module("launch_ros.actions", Node=NodeAction)
    launch_ros = _module("launch_ros", actions=ros_actions)
    sysmod = __import__("sys").modules
    for name, mod in (("launch", launch), ("launch.actions", actions), ("launch_ros", launch_ros), ("launch_ros.actions", ros_actions)):
        monkeypatch.setitem(sysmod, name, mod)
    return rec
