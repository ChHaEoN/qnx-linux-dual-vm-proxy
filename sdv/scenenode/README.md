# sdv/scenenode: the cluster's feeds from live Autoware topics

Three rclcpp nodes in one image: `sdv_scene_node`, here first, `sdv_drive_node`, in "The drive state's node" below, and
`sdv_backup_node`, in "The backup's node".

`sdv_scene_node` subscribes to six Autoware topics and `/clock`, and sends the cluster's QM scene and
navigation feed, one QCQ1 datagram every 50 ms ([QM-FEED.md](../cluster/QM-FEED.md)). It publishes nothing. It is a thin
shell over [sdv/cpp/scene](../cpp/scene/README.md)'s `scene_core`, which holds every rule of what is shown (S1 to C1 there);
`sdv-scene-send` is the same core over a recording.

| file | what it is |
|---|---|
| `src/sdv_scene_node.cpp` | the node: the subscriptions, each message's fields as the core's structs, the arrivals, the threads, the sockets, the end |
| `src/sdv_drive_node.cpp` | the drive state's node |
| `src/sdv_backup_node.cpp` | the backup's node |
| `ros-node-start.sh` | the start line of each of them, and of [the feeder](../rosvss/README.md), on the Orin |
| `CMakeLists.txt`, `package.xml` | the colcon package `sdv_scenenode`; it compiles `scene_core`, `clbackup_core` and five sdvcpp sources from `sdv/cpp`, unchanged |
| `Dockerfile`, `build_image.py` | the `sdv-scenenode` image, FROM Autoware 2.1.0's amd64 manifest digest, or with `--arch arm64` from the arm64 one: `build` makes it, `pin` gives its entry in [images.json](../stack/images.json), `compile` makes the nodes alone |
| `scenepeer.py` | the tests' other side: made-up messages out, datagrams in |

## The topics

| topic | type | what is taken from it |
|---|---|---|
| `/localization/kinematic_state` | `nav_msgs/Odometry` | frame, x, y, heading, forward speed, yaw rate |
| `/planning/mission_planning/route` | `autoware_planning_msgs/LaneletRoute` | frame, uuid, each segment's preferred lanelet, the goal |
| `/api/routing/state` | `autoware_adapi_v1_msgs/RouteState` | the state |
| `/planning/mission_remaining_distance_time` | `autoware_internal_msgs/MissionRemainingDistanceTime` | both values |
| `/planning/trajectory` | `autoware_planning_msgs/Trajectory` | frame, each point's x and y |
| `/perception/object_recognition/detection/objects` | `autoware_perception_msgs/DetectedObjects` | frame, each object's most probable class, box centre, heading and size |
| `/clock` | `rosgraph_msgs/Clock` | the simulated time, where a simulator publishes one: rule T1 of the core, whether its seconds are the wall's |

The route and its state are asked for RELIABLE and TRANSIENT_LOCAL, as they are offered: a node that starts late still gets
them. The streams are asked for BEST_EFFORT and VOLATILE, which any offer meets; a display never makes a publisher of
Autoware repeat or wait. rclcpp itself adds one subscription to every node, `/parameter_events`; nothing here reads it. The
node has no publisher, no service and no client.

## What the node decides

- **Arrival.** The monotonic clock when the message reaches the node's callback. No message's stamp is compared with a clock; `/clock`
  itself is, by how far each of the two has moved (T1).
- **Who came first.** ARRIVED counts only for a route that was there before it. A node that starts late gets both at once and
  in any order, so it goes by the order in which the two were published (DDS's source timestamps, compared with each other
  only). Route first: the cluster shows "arrive". ARRIVED first: it was another route's, and nothing is shown until the state
  changes. When the wall clock was set back between the two, that order is read wrongly, until the next of either.
- **A route with no uuid** takes its header stamp in the uuid's place in the route id.
- **A rotation that is none** (all zero, say) gives no heading, so there is no pose, or the object is lost (S3).
- **An object's heading** is its pose's, whatever its `orientation_availability` says: a box in its right place with a doubtful
  heading tells more than none. So a drawn heading is no word that the detector knew it.
- **A polygon** has its size in its footprint, which is not read: such an object is lost (S3). A cylinder's size is its
  diameter twice and its height.
- **Too large a message** is taken as one whose content is not known, so that no tick has to go through it: over 4096 points
  no path; over 512 objects no list, with the cut bit; over 4096 lanes the route's id alone, with no turn, street or limit.
  Each is counted. (A stream's message far larger than the socket buffers is lost in DDS before it reaches the node: its part
  ages, as if its source had stopped.) `too large` and `wrong frame` may both count one message.
- **Threads.** The sending has the main thread and calls nothing of ROS. Each subscription has its own, so a message that takes
  long to read delays neither the sending nor another topic. An exception in one is counted, and the thread goes on. A
  message DDS cannot read never reaches the node.

## Running it

    sdv_scene_node --map-file F --pack P --bind A --to A [--to2 A] --utc-offset-min N

The options, the refusals and the sockets are `sdv-scene-send`'s ([its README](../cpp/scene/README.md), "The sender"), without
`--recording`; ROS arguments are refused. It runs in its image, by the ID images.json pins, under the project entrypoint
([aw-entrypoint.sh](../aw/aw-entrypoint.sh)), in the network and DDS domain Autoware has. It ends on SIGTERM (`docker stop`) or
SIGINT with one line of counts on stdout and exit status 0; 1 is a refusal or a failure, 2 the command line. No line of its own
holds an address, a path or a value.

## The drive state's node

`sdv_drive_node` turns three AD API topics and the vehicle's own report into lines on its stdout, which [sdv-drive-state](../cpp/drivestate/README.md) on
the host reads. That program has the gRPC client and every rule of what the cluster is told; the form of a line is in its README.

| topic | type | asked for |
|---|---|---|
| `/api/system/heartbeat` | `autoware_adapi_v1_msgs/Heartbeat` | BEST_EFFORT, VOLATILE, as offered |
| `/api/operation_mode/state` | `autoware_adapi_v1_msgs/OperationModeState` | RELIABLE, TRANSIENT_LOCAL, as offered |
| `/api/fail_safe/mrm_state` | `autoware_adapi_v1_msgs/MrmState` | RELIABLE, TRANSIENT_LOCAL, as offered |
| `/vehicle/status/control_mode` | `autoware_vehicle_msgs/ControlModeReport` | RELIABLE, VOLATILE, as Autoware's own nodes ask |

A line's `t` is the message's arrival on the monotonic clock, which a container and its host share. After a silence of the
heartbeat longer than three of its periods (D2 of [sdv-drive-state](../cpp/drivestate/README.md), the same constant) the node
asks for the two latched states anew: the reader has forgotten them, and a stack that only stalled does not publish them
again. The vehicle's report comes again and again by itself. The node takes no option, publishes nothing, and ends with status 0 on a signal and 1 when its reader is gone.

    docker run <the stack's flags, network and DDS domain> <the pinned ID> <the node> | sh drive-state-start.sh

## The backup's node

`sdv_backup_node` is the cluster's second source, QCB1 ([sdv/cluster](../cluster/README.md), "The backup source"), where the platform is
fed from the driving stack's topics and no CAN frame carries the speed and the gear. `sdv-cluster-backup` reads them off the bus,
this node off the two topics; the datagram, its age rule and its period are the same code, `clbackup_core`.

| topic | type | asked for |
|---|---|---|
| `/vehicle/status/velocity_status` | `autoware_vehicle_msgs/VelocityReport` | BEST_EFFORT, VOLATILE, the last one |
| `/vehicle/status/gear_status` | `autoware_vehicle_msgs/GearReport` | BEST_EFFORT, VOLATILE, the last one |

    sdv_backup_node --bind A --to A [--port 7193]

- **What it shares with the first path.** The vehicle's report and the DDS under it. Not the feeder, the databroker or the cluster's
  feed program: each can end and leave it.
- **The values.** The speed is rounded to the bus's step, so both backups give one number for one speed. The gear is the feeder's: each
  forward gear 1, each reverse gear -1, park and neutral 0. A report with no such value (no gear, a number
  that is none, a speed the bus could not carry) is counted as malformed and takes nothing else away.
- **Their age** runs from the time the publisher wrote the report, by DDS's own stamp, not the message's (it may be a simulator's
  time). So a report that waited is as old as it is. The wall clock set back meanwhile makes it as old as it can be.
- **One of the two backups runs at a time**: the cluster follows one sender's run. Which one follows from the feed: `vcan`
  the bus's, `ros` this one. With both, the one that started first keeps the cluster, and shuts the other out even when it has no
  value to send. So `ros-node-start.sh backup` refuses while `sdv-cluster-backup` runs, and
  `vehicle.py up` while this node's container is there.
- **Two publishers of one topic** are not told apart: the value sent is whichever came last. The line of counts at the end names,
  for each topic, the most publishers there were at once.

It publishes nothing, ends on a signal with one line of counts and status 0, and with 1 for a failure and 2 for its command line.

## On the Orin

    ROS_IMAGE=<ID> SDV_CONTAINER_CPUSET=<N[,N...]> FEED_BIND=A FEED_TO=A sh ros-node-start.sh backup

`ros-node-start.sh` starts `backup`, `scene`, `drive` or the `feeder` in a container beside the driving stack: by the image's ID, on
the cpuset assigned to the stack, with the memory and process limits every container of the stack has, in the DDS domain of
[ros-env.json](../aw/ros-env.json). Each also has a CPU limit, so that a publisher that runs away does not take the hazard
application's cores: a quarter of a core for the three that show something, one core for the feeder. The limits are design values,
not tried on the Orin. Its head names each one's variables.

## The image

A change to `scene_core`, to `drive_core.hpp`, to one of the sdvcpp sources or here means a rebuild and a new pin:

    python3 sdv/scenenode/build_image.py build
    python3 sdv/scenenode/build_image.py pin --image ID

`images.json` pins an image of each architecture. `build --arch arm64` makes the Orin's, from the same Dockerfile on the arm64 member of
the base, which has to be in the store, and `pin --arch arm64` gives its member of the entry. On a PC the compiler
runs under emulation.

    python3 sdv/scenenode/build_image.py compile --arch arm64 --out DIR

compiles the three nodes in a container of the base and makes no image.
[tests/test_sdv_backup_node.py](../../tests/test_sdv_backup_node.py) does that, runs the backup's node on made-up reports and reads the
datagrams with the cluster's receiver and mode logic; with `SCENENODE_ARM64=1` it does the same for arm64, under emulation.

[tests/test_sdv_scenenode.py](../../tests/test_sdv_scenenode.py) runs the pinned image, each run in a network namespace of its
own, and reads every datagram with the cluster's C decoder; the drive state's node runs there too, its lines read by sdv-drive-state.

## What it does not demonstrate

A run beside Autoware, on the PC or on the Orin: every message the tests show was made up, and Autoware's own publishers were started for their QoS
alone. Nor any node on the Orin (under emulation on a PC they start there, no more), any timing, or anything certified: this is the QM layer, every value is simulated,
and the objects are the simulator's own vehicles, not a perception output. What `scene_core` leaves open is in
[its README](../cpp/scene/README.md).
