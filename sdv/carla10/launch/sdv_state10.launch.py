#!/usr/bin/env python3
"""sdv_state10.launch.py -- the kinematic state of CARLA 1.0's native path: the e2e glue's two nodes and arm A's node
(sdv/carla10; SDV Phase 9's CARLA 1.0 switch; arm A).

The switch's specification, its 3.2 and 3.3 (the project's local design notes; not in this tree). Run in the -aw-state10
container of the pinned Autoware image or of the client image built on it, whose packages these are, with
the export's tree mounted read-only:

    ros2 launch /sdv/sdv/carla10/launch/sdv_state10.launch.py

  1. carla_state_publisher (autoware_carla_interface, the Autoware image's own): the GNSS pose and the converter's twist into
     an Odometry, published on PRIVATE, a topic of this project's, instead of the kinematic state; its map to base_link
     transform on /tf stays on (publish_tf at the package's default, as every parameter of the node);
  2. autoware_vehicle_velocity_converter: the velocity report into the twist TWIST;
  3. arm A's node, ../odom1_10.py (a project file, not a package, so a process run by the launch's own Python): one Odometry
     per stamp from PRIVATE and TWIST onto the kinematic state.
Nodes 1 and 2 carry the package, executable, name, output, parameters and remaps of CARLA 1.0's
PythonAPI/examples/av_stacks/autoware/run/e2e_state_publishers.launch.py (read out of the CARLA image by the probes; written
here, not copied), but for node 1's odometry output, remapped to PRIVATE. Left out of that file: its acceleration node (our
sdv_autoware.launch.xml, kept as the next paragraph says, runs its own from the kinematic state) and its camera
republishers, relays and frame aliases (no camera, D21). No sim time is set on any node, as CARLA's launcher runs that file.
No launch argument.

There is no sdv_carla.launch.xml on the 1.0 path (no interface node, no actuation converter, no shim remaps); Autoware runs
by sdv/carlaif/launch/sdv_autoware.launch.xml, with its existing launch behaviour: it has one more argument,
sdv_graph_path, whose default is upstream's graph, so a run that passes none behaves as before; the graph the 1.0 runs are
to take is sdv/carlaif/config/autoware-main-sdv.yaml.

DOES NOT SHOW: that the glue publishes on a run what the probes read, or that ROS's launch reads this file as the tests'
stand-ins do; any timing.
"""
import os
import sys

from launch import LaunchDescription  # type: ignore[attr-defined]  # mypy, given sdv/carla10, takes this folder for ROS's launch
from launch.actions import ExecuteProcess
from launch_ros.actions import Node

ODOM1 = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "odom1_10.py")
PRIVATE = "/sdv/carla10/carla_state_publisher/odometry"            # odom1_10.py's PRIVATE (a test holds the two equal)
TWIST = "/sensing/vehicle_velocity_converter/twist_with_covariance"


def generate_launch_description():
    return LaunchDescription([
        Node(
            package="autoware_carla_interface",
            executable="carla_state_publisher",
            name="carla_state_publisher",
            output="screen",
            remappings=[
                ("~/input/pose_with_covariance", "/sensing/gnss/pose_with_covariance"),
                ("~/input/twist_with_covariance", TWIST),
                ("~/output/odometry", PRIVATE),
            ],
        ),
        Node(
            package="autoware_vehicle_velocity_converter",
            executable="autoware_vehicle_velocity_converter_node",
            name="autoware_vehicle_velocity_converter",
            output="screen",
            parameters=[
                {
                    "speed_scale_factor": 1.0,
                    "frame_id": "base_link",
                    "velocity_stddev_xx": 0.2,
                    "angular_velocity_stddev_zz": 0.1,
                }
            ],
            remappings=[
                ("velocity_status", "/vehicle/status/velocity_status"),
                ("twist_with_covariance", TWIST),
            ],
        ),
        ExecuteProcess(cmd=[sys.executable, ODOM1], name="sdv_odom1", output="screen"),
    ])
