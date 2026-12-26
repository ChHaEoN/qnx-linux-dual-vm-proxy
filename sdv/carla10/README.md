# sdv/carla10 -- CARLA 1.0's native Autoware path

The closed loop moves from CARLA 0.10.0's Python bridge (`sdv/carlaif`) to CARLA 1.0's native ROS 2 interface.
This directory holds the 1.0 path's files: the client image, which `sdv/stack/images.json` pins beside the server image,
the vehicle side (the project client, arm A's node, the kinematic state and the publisher checks, run with the SDV
diagnostic graph through the Autoware launch's argument, below), the take side and the re-render, each tool mounted into
the client image from the export.

CARLA 1.0 drives, their takes, recordings and records are never compared with any CARLA 0.9.16 or 0.10.0 take, recording
or record. The 0.9.16 and 0.10.0 files stay as they are; for them, see `sdv/carla/README.md`.

| file | what |
|---|---|
| `Dockerfile`, `build_image.py` | the client image, `sdv-carla10client:local`, run by ID only (`sdv/stack/images.json`'s `carla10client` entry) |
| `wheel.lock` | the CARLA 1.0 client wheel, `carla-1.0-cp312-cp312-linux_x86_64.whl`, by its sha256; the wheel is never kept in the tree |
| `client10.py` | the project client: the ego and its two sensors, the tick, the objects, the teleport (the vehicle side, below) |
| `odom1_10.py` | arm A's node: one kinematic state per stamp from the e2e glue's two |
| `launch/sdv_state10.launch.py` | the kinematic state: the e2e glue's two nodes from the Autoware image, and arm A's node |
| `pubcheck10.py` | the publisher checks of the 1.0 path, read before the first route and after the last drive |
| `rerender10.py` | the re-render: a 1.0 take's frames, made after the drive on a rendering 1.0 server (below) |

## The re-render

A 1.0 drive renders nothing: its server runs without rendering and no camera rides on any actor. A take's frames are
made afterwards, never during a drive, by `rerender10.py` on a rendering 1.0 server on the PC's Linux boot: one fresh
server, with nothing else on the GPU. It runs in a container of the client image, by ID, as `python3` under
`LAUNCH_ENV`, with the export's tree mounted read-only, the take bound read-only at `/sdv-take` and an empty folder
bound at `/sdv-frames`, and it connects to 127.0.0.1 only, where the server's ports are published.

    python3 sdv/carla10/rerender10.py check --take DIR
    python3 sdv/carla10/rerender10.py render --take DIR --out DIR [--host H] [--every N]

`check` reads the take alone and connects to nothing. Before connecting, both refuse a take that is not `follow10.py`'s
four files with their sums, a completed passive take of the taxi by a 1.0 client and server, named
`<yyyymmdd>-carla10-<n>[suffix]`, with the transform on every step and its frames consecutive. `render` also refuses an
output folder that does not exist, is not writable, is not empty or lies inside a work tree. After connecting it refuses
a server that is not 1.0, a world that already holds a vehicle or a sensor (the server must be fresh; read before any
`load_world`, which would destroy them, and again after one), a map that is not the take's after one `load_world`, and
settings that do not read back as synchronous at the take's step with rendering on.

The vehicle, of the take's blueprint under a role of its own (never `ego`, and not registered for Autoware control), is
spawned half a metre above the first step's transform (a spawn touching the road can be refused), with physics off, and
set at each step's recorded transform before each tick, its front wheels turned only to look right, by
`set_wheel_steer_direction` from the recorded steer, where the client has that call. Two cameras ride on it, chase and
front. By default every second step of each view (`--every`) is written as an RGB PNG with a band at the bottom that
reads SIMULATED with the CARLA credit (CARLA assets, CC-BY); no other value is drawn on a frame. `frames.json` lists
each frame with its step, the take's frame and its simulated time, and `frames.sha256` holds the sum of every file
written. At the end the cameras and the vehicle are destroyed and the world's settings are put back, whatever ended the
render, with a short client timeout; a server that does not answer, or a Ctrl-C during that cleanup, skips the server
calls left, and the files and the verdict are still written. The last line on stdout is the verdict, one JSON object;
the exit is 0 when it rendered, 1 when it was refused after connecting or failed, 2 when it was refused before
connecting (a usage error included), and, as `follow10.py`'s, 130 for a Ctrl-C and 143 for a SIGTERM. `-h` prints
argparse's help and exits 0, with no verdict.

1.0 frames are never compared with any 0.10.0 take or frame, and a 1.0 take is never re-rendered in 0.10.0's world.

**What the re-render does not show.** It was run on a stand-in of the 1.0 client module and synthetic takes only. That a
rendering 1.0 server answers or renders on the Linux boot, that its cameras deliver their images as the stand-in does,
that the wheels turn on 1.0, that 1.0 accepts the lifted spawn, or that the client image runs the file is not shown. The
vehicle is placed, not driven: no physics, Autoware, monitor, or wheel and suspension state the take did not record is
in a frame. No timing is taken or claimed.

## The vehicle side

The 1.0 path has no Python bridge and no actuation converter: the server's native ROS 2 interface takes Autoware's
`control_cmd` and publishes `/clock`, the GNSS pose and the six vehicle reports itself. Three project files and two
upstream nodes give it the rest. Each runs in a container of the client image, but for the state launch, which runs in
the run's Autoware image (`images.json`'s `autoware` entry on 1.9.0, and on 2.1.0 its `autoware2` entry, the client
image's base); each has the export's tree mounted read-only, so a change to one rebuilds nothing.

`client10.py --scenario {t1,t3,t4,t5}` is the project client, one process with the carla 1.0 client and rclpy. It waits
for the server's version answer (an open port proves nothing) and refuses a server or a client module that is not 1.0, a
world that is not `Town10HD_Opt` and a world that already holds a vehicle. It sets synchronous mode at the generated
contract's step (`CARLA_STEP_MS` / 1000) and turns the server's transform publishing off, each read back, before it
spawns the ego: `vehicle.taxi.ford`, role `ego`, `ros2_autoware_control` true, at the scenario's start as
`sdv/carla/town10.py` gives it. On the ego it attaches a `util.actor.empty` named `base_link`, `BASE_LINK_OFFSET_M`
(town10.py's) behind the actor origin, and on that the two sensors whose output becomes the kinematic state,
`sensor.other.vehicle_status` and `sensor.other.autoware_gnss`; nothing else, no camera, LiDAR or Traffic Manager. After
one tick it reads back the steering curve the server sets on a vehicle registered for Autoware control, which must be the
flattening read whole, and prints the line the publisher checks look for; the curve is read, never written. Then it is
the only client that ticks: each tick starts at least one step of wall time after the last one began, as the bridge's
`max_real_delta_seconds` paced it, and is followed by the detected objects of its snapshot on
`/perception/object_recognition/detection/objects`: one object per vehicle but the ego, an empty list when there is none,
written for this project from the bridge's function as read, not copied. It takes `/initialpose` on the bridge's two
subscriptions and moves the ego there by `set_transform`, the origin at the driving lane's height under the target as the
probes' teleports ran (not the bridge's drop from above), then zeroes its target velocity and angular velocity before the
next tick, without which the native control keeps the speed across the jump. A target that lies on no driving lane (read
without projecting to the road) is refused; an ego that left the lanes is still put back. Its ROS node carries the bridge's
node name, `autoware_carla_interface`, for compatibility with `p3_teleport.py`, described in the project's local
design notes, not in this tree. The node is this project's. At SIGTERM or SIGINT it destroys what it spawned and puts
the world back to asynchronous mode. It holds no gear and applies no control of any kind.

`launch/sdv_state10.launch.py` runs the e2e glue from the Autoware image's own packages, `carla_state_publisher` and
`autoware_vehicle_velocity_converter`, with the names, parameters and remaps of CARLA 1.0's
`e2e_state_publishers.launch.py`, but for `carla_state_publisher`'s odometry, which goes to a topic of this project's;
`/tf`'s map to base_link stays with it. Beside them it runs arm A's node, `odom1_10.py`. `carla_state_publisher` publishes
two messages for most stamps, the later carrying the next stamp's twist, so `twist2accel` would read a velocity step with
no time step; the node republishes, once per stamp, the message whose twist equals the velocity converter's twist of that
stamp, by value, not by order, so every reader sees one kinematic state per stamp. On Autoware 1.9.0 (`images.json`'s
`autoware` entry), Autoware runs by `sdv/carlaif/launch/sdv_autoware.launch.xml`, with its existing launch behaviour (it
has one more argument, `sdv_graph_path`, whose default is upstream's graph, so a run that passes none behaves as before;
the graph the 1.0 runs are to take is `sdv/carlaif/config/autoware-main-sdv.yaml`): no Autoware parameter changes but
that graph's one timeout, and there is no `sdv_carla.launch.xml` on the 1.0 path. On Autoware 2.1.0 (`images.json`'s
`autoware2` entry, the client image's base), Autoware runs by `sdv/carlaif/launch/sdv_autoware2.launch.xml` instead, with
the graph `sdv/carlaif/config/autoware-main-sdv2.yaml`, autoware_launch 0.53.0's graph with the same changes as the 1.9.0
graph; for `map_based_prediction` the launch also sets its three `lane_change_path_suppression` parameters at the node's
own defaults, which 0.53.0's config yaml for the node lacks (they reach every node launched after them in that file, and
the other nodes leave them unused). The 1.9.0 launch and graph stay as they were, and
[sdv/carlaif/README.md](../carlaif/README.md) says how the two launches differ. The kinematic state's twist carries the
lateral velocity of the point the server's velocity report is taken at, not base_link's.

`pubcheck10.py --log FILE [--capture FILE]` reads the ROS graph once everything is up and again after the last drive, as
`sdv/carlaif/pubcheck.py` does on 0.10.0, and exits as that file does: 0, 1 for a problem, 2 for a refusal. Its seven
items: one publisher on each topic of the kinematic state's path (arm A's node, and `carla_state_publisher` on its own
topic), the acceleration, the converter's twist, `/clock`, the GNSS pose and the six vehicle reports (one endpoint each of
the server's, whose endpoints carry no ROS node name), the empty cloud and the grid; no endpoint of an actuation converter
or a steering shim; the server's and the claim node's readers of `control_cmd`; no LiDAR, camera or rviz; the client's
curve line and, with a take, the take's settings and curve; the client alone on the objects; and `carla_state_publisher`
alone among the nodes that could publish map to base_link on `/tf`, with no transform from the server, arm A's node or the
client on `/tf` or `/tf_static`.

Arm B (`twist2accel` fed from the converter's twist, by a second Autoware launch) and option K (the client publishing the
kinematic state itself) are not this path's. Neither are a steering shim and the image's
`autoware-carla.yaml` diagnostic graph.

Every record of a 1.0 run says, once each:

1. the native interface applies the control: the server takes `control_cmd`, writes the integrated acceleration as the
   body's speed and steers through its MKZ table, on the taxi with no shim; there is no actuation command; the taxi turns
   tighter than Autoware's model for the commanded angle;
2. a project node spawns the two sensors whose output becomes the kinematic state, ticks the world, publishes the objects
   and teleports the ego;
3. the glue's two nodes come from the Autoware image, plus arm A's node, a project node that republishes one kinematic
   state per stamp;
4. a project node feeds the perception path with an empty cloud;
5. the gear: `gear_cmd`, PARK included, is received and discarded; the report reads NEUTRAL until the first control and
   DRIVE from then on, never PARK; under acceleration control `get_control()`'s gear reads 0; after arrival Autoware's
   own stop hold keeps the ego still;
6. no GPU device on any container;
7. the base_link offset, `BASE_LINK_OFFSET_M`, and the map, `Town10HD-aw-n28`, by its three hashes;
8. the run is not compared with any 0.10.0 run;
9. under arm B only, which is not this path: the kinematic state carries two messages per stamp, the later with the next
   stamp's twist, and the claim node reads both, with a named read of kind 2's speed beside it;
10. the MRM stops through the drive, their cause inferred as Autoware's diagnostic timing and not the native path's, with
    a read of them.

## The server image

`images.json`'s `carla10` entry pins CARLA's own image, `carlasim/carla`, release 1.0, by the digest its first pull
read (trust on first use: the pull was by tag, every later use is by digest). The image is linux/amd64 only, and the
digest is a single-platform manifest with no index, so under the containerd image store the image ID is that manifest
digest; the entry also holds the config digest, read from a `docker save` stream, the identity no store changes. In WSL
the image runs only by digest, with `--pull never --platform linux/amd64`, under its own user. A copy loaded into another
store may have no repo digest; it is then run by ID once its config digest reads equal to the entry's. The project never
bundles, deploys, scans or pushes it.

## The client image

`build_image.py wheel --out DIR` copies the wheel out of the server image into DIR, a folder outside the repo (judged by
file identity too, since drvfs ignores case): a container is created by the server's digest with `--pull never`, under a
name of the script's own, and never started, the one file is copied, and the container is removed whatever ended the
create or the copy, a timeout or an interrupt included; when a create gave no ID, it is removed by its name. The copy
must have the lock's sha256, and a copy that fails leaves nothing behind.

`build_image.py build --wheels DIR [--proof]` builds the image in WSL from the repo root. `--wheels` holds the wheel,
checked against `wheel.lock`'s sha256. Nothing is fetched: the base is Autoware's Jazzy 2.1.0 image by its amd64
manifest digest (`images.json`'s `autoware2.amd64.manifest_digest`), read in the image store by `autoware2`'s index
digest and never pulled, and the build runs with `--pull=false` and `--network=none`. The base's ENV puts its own venv,
`/opt/autoware-venv`, first on PATH, so the client's venv is made by `/usr/bin/python3`, named by its path. The context
holds the Dockerfile, the lock, the entrypoint and the wheel, and nothing else.

The wheel goes into a venv, `/opt/sdv-carla10/venv`, with the system's site packages, installed with `--no-index
--no-deps --require-hashes`, and the build imports it once and fails unless it is 1.0 from the venv. The image's
entrypoint is `sdv/aw/aw-entrypoint.sh`, copied in; it runs as `aw`. The image carries the venv and the entrypoint
only: every project tool the 1.0 path runs in it is mounted read-only from the export, so a change to a tool rebuilds
nothing. Every command run in the image is given under `build_image.py`'s `LAUNCH_ENV`:

    export PATH=/opt/sdv-carla10/venv/bin:$PATH

so that `python3` is the venv's Python, which sees carla and, through the setup files the entrypoint sources, rclpy and
the message packages. The labels are the base digest, the digest of the staged project files (the entrypoint and the
lock) and the wheel's sha256, so a changed lock or entrypoint means a rebuild and a new pin. In WSL the image runs by
the entry's ID; a copy loaded into another store runs by ID once its config digest reads equal to the entry's.

`build_image.py proof` reads, inside the image by its ID with no network and only `sdv/aw` mounted, in one Python
process: which `python3` runs, carla's version and module and the client's own version, rclpy and the message modules
the 1.0 client and its nodes import, the venv's distributions, and that the image holds no project tool. The entrypoint
that runs is the tree's, mounted as every run mounts it; the baked one is held by the build, never run. Its record is
a functional result and stays with the run. A rebuild never removes the image `images.json` pins. The image is in no
bundle and no deploy set, is never pushed, and the stack never starts it.

## The take side

The take side of a drive is three clients, each written anew from its 0.10.0 counterpart in `sdv/carla` (whose files
stay as they are). Each runs in a container of the client image on WSL with `--network host`, as `python3` under
`LAUNCH_ENV`, with the export's tree mounted read-only, and reaches the 1.0 server on WSL's loopback, 127.0.0.1, only.
None runs the Windows firewall check, since no Windows client exists on this path. None ticks the world, applies its
settings, loads a world, applies physics, moves an actor or sets a velocity: `FORBIDDEN` in each file lists the calls it
never makes, and only `npc10.py` spawns, controls and destroys, the actors of role `npc` alone. `hold10.py` is no part of a take: it applies
the ego's hand brake while an update asks for the hold, and belongs to no drive that is recorded.

| file | what |
|---|---|
| `follow10.py` | The passive take: it follows the ego (role `ego`, `vehicle.taxi.ford`) through `world.on_tick()` while the project client ticks, and writes a take of `follow010.py`'s four files to `/sdv-takes/<name>`, a folder the run binds outside every work tree. Every step also holds the ego's transform, so that a re-render can place the ego where it was. |
| `npc10.py` | The stopped NPC: `npc010.py`'s place, hold, gap and destroy for 1.0, a `vehicle.lincoln.mkz` with role `npc` beside the ego found by role `ego`. It is never the ego's blueprint, and its `ros2_autoware_control` is set false and read back so after its spawn. |
| `hold10.py` | The ego as the car of [`sdv-hold`](../cpp/hold/README.md): its speed, its hand brake as the server gives it back, and the hold, which counts only once that brake reads back. The park lock is derived, since this interface has no PARK: on once the hand brake reads on and the car has stood for `PARK_AFTER_S` of the snapshots' time. Tested with a stand-in for the server. |
| `sensors10.py` | The read of the world's sensors: `sensor.other.vehicle_status` and `sensor.other.autoware_gnss` on the `base_link` actor whose parent is the one ego, and no other sensor anywhere. |

    python3 sdv/carla10/follow10.py take --name <yyyymmdd>-carla10-<n>[suffix] [--max-frames N]
    python3 sdv/carla10/npc10.py place --spawn N --out FILE [--hold-s S]
    python3 sdv/carla10/npc10.py destroy
    python3 sdv/carla10/sensors10.py --out FILE

**The take name** is `<yyyymmdd>-carla10-<n>[suffix]`. The 0.10.0 pattern (`-carla010-`) and 0.9.16's (`-carla-`) never
match it, and it matches neither, so a 1.0 take is never read as another release's, and it is never compared with one.

**The take's rules** are `follow010.py`'s for 1.0. After connecting, the take is refused with its reason when client and
server are not both 1.0; when not exactly one actor carries role `ego`, or that actor is not the taxi; when the world is not
synchronous at `CARLA_STEP_MS` / 1000 at attach, every `REREAD_FRAMES` frames or at the end, but for the project client's
end (below); when the steering curve, read whole, is not the flat curve (1.0's read has no class-default prefix); when a
frame is not the previous plus one or not one step of simulation; and when a frame's throttle, brake or gear is not zero.
Under the native interface's acceleration control only the steer carries anything, so a non-zero one is a control another
client applied. Each step's transform, velocity, acceleration and angular velocity come from the ego's entry in that tick's
own snapshot, and its control from the ego's read in the tick callback. The follower's own listening sockets are read at
the start and the end from the container's `/proc` (its socket inodes in `/proc/self/fd`, matched against
`/proc/self/net/tcp` and `tcp6`): one listener, or a read that fails, refuses the take. Before connecting it refuses a bad
name, another host, a host that is not Linux, a take root that is not a writable folder, a take folder that exists or lies
inside a work tree, and a tree with no generated contract. `npc10.py` and `sensors10.py` refuse, before connecting, an
output whose folder this user cannot write or that lies inside a work tree.

**The take's end.** A take ends when the ego is gone from a tick's snapshot, after no frame for `IDLE_TIMEOUT_S`, or after
`--max-frames` frames, and the world settings are then read once more. The project client ends a drive by destroying the
ego and what rides on it, ticking once and putting the world back to asynchronous mode with no fixed step, so the follower's
read may land before or after that change. A re-read or the end read therefore holds as the tie or in that teardown form
(`synchronous_mode` false, `fixed_delta_seconds` none), and each read records the form it held in. One in the teardown form
holds only when no frame the ego is in follows it and the take ends ego-gone. A completed 1.0 take thus ends `ego-gone`,
with its end read the tie or the teardown form, or `idle` or `max-frames`, with its end read the tie. A SIGTERM, `docker
stop`'s signal, ends `follow10.py` and `npc10.py` as a Ctrl-C does: the take keeps its record and sums, the NPC is destroyed
and its end line written, and the exit is 143, or 130 for a Ctrl-C.

**What the take side does not show.** The stand-in tests do not show how the real server behaves.
The zero throttle, brake and gear rest on the probes: a passive client's
read with no Autoware running, and the ticking clients' records while Autoware drove; no probe read a passive client's
control while Autoware drives. The project client's end is modelled on the stand-in from its source.
After an ego-gone end, a read in the teardown form no longer shows that the world stayed synchronous after the last read
that held as the tie: the frames since are held to one step each and to the zero control only. That a container's first
process gets `docker stop`'s SIGTERM is not shown. The listener read ran on stand-ins of `/proc` and on a test process's
own. The work tree check sees only what the container mounts. No scenario file,
map or `base_link` offset changes for 1.0 (the switch keeps `Town10HD-aw-n28` and the offset), and no 1.0 take is encoded
or re-rendered here.

## What this does not show

That the client in the image reaches a 1.0 server, that the 1.0 server drives Autoware, that a tool mounted into the
image runs, or anything on an arm64 host: no arm64 image is built, since the server image and its wheels are linux/amd64
alone. The vehicle side's files are tested on stand-ins only, so it is not shown that the server, the glue or Autoware
behave as those do, that a teleport at the lane's height settles under native control, that an empty object list changes
nothing on a drive, that the publisher checks see every endpoint, or that the kinematic state carries one message per
stamp on a run. For Autoware 2.1.0, the tests read its launch and graph as text: that its aggregator checks only what
they mirror, or which nodes of a running graph take the launch's three parameters, is not shown. No timing is taken or
claimed.

The 1.0 server's own interface always reports `/vehicle/status/control_mode` AUTONOMOUS, as Autoware's bridge for the earlier servers
does: a cluster fed from such a drive keeps a takeover request red until the MRM state is NORMAL or the operation mode is LOCAL or
REMOTE, whoever steers ([sdv-drive-state](../cpp/drivestate/README.md), "Who has the car").

## The encoder

A passive 1.0 take becomes a recording of run type `carla10-autoware`, written anew beside the 0.10.0 encoder in
`sdv/carla`, whose files stay as they are. It runs in WSL with the sim venv's Python, as `encode010.py` does, and reuses
`encode.py`'s functions read-only. The conversion is written in one place, `sdv/sim/carla10_iso.py`, which imports neither
0.9.16's conversion nor 0.10.0's.

| file | what |
|---|---|
| `encode10.py` | The take as a recording directory: `carla.log`, its sums, the take's `steps.jsonl`, `summary.json` and, only when verify passes, `manifest-line.json`. It is judged under the contract's live default for `carla10-autoware` (profile 6, source vehicle `carla10-taxi`), read at run time; under a generation that does not compile that profile, the recording is judged by its own row and says `PROFILE-NOT-COMPILED`. |
| `../sim/carla10_iso.py` | 1.0's conventions, each named with how it was read, and the steering law on the flat curve: the applied steer with a speed term, its two coefficients PROBED on CARLA 1.0 takes. |

    python3 sdv/carla10/encode10.py record --take DIR --name <yyyymmdd>-carla10-<n>[suffix] [--root DIR]
    python3 sdv/carla10/encode10.py verify DIR

**The take's rules** are `follow10.py`'s, held again: the version, the taxi, role `ego`, the step keys with the transform,
the flat curve read whole, the zero throttle, brake and gear on every step, and the world settings at every read. A re-read
or the end read in the project client's teardown form holds only for a take that ended `ego-gone` with no frame after the
read. The map is recorded, never compared with `follow10.MAP`; a name past the manifest line's param limit, or with a
space or a character that is not printable ASCII, is refused.

**The values.** The speed and the longitudinal acceleration are the vectors along the forward vector, the yaw rate is the
snapshot's, negated, and the steering angle is the law's at that step's speed, `delta = k1 x s + k2 x s x |v|`, `s` the
applied steer. The speed, the acceleration and the yaw rate are the snapshot's, at `get_velocity()`'s point, taken
(INFERRED) as on the axis ahead of the actor origin; the longitudinal acceleration there differs from base_link's in turns
by the centripetal term. The gear is the control's: kind 4's gear slot is 0 on every frame and checks nothing. So the
recording is made from the take alone, and verify makes the log again from the recording's own steps.

**What the encoder does not show.** Its tests use a stand-in of the 1.0 client module's take and a synthetic contract only.
A recording every rule accepts agrees with the rules' own kinematic model through the law; that the rules or the law are
right is not shown. A 1.0 recording is never compared with a 0.9.16 or 0.10.0 one. No timing is taken or claimed.
