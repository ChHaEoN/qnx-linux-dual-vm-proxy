# sdv/cpp/scene: the sender of the QM feed

The Orin's side of the cluster's QM scene and navigation feed . It turns what Autoware publishes into one
QCQ1 datagram every 50 ms; the layouts of the datagram and of the map pack are in [QM-FEED.md](../../cluster/QM-FEED.md).
The sender here reads a recording; the live ROS node over the same `scene_core` is [sdv/scenenode](../../scenenode/README.md).

| file | what it is |
|---|---|
| `scene_core.hpp`, `scene_core.cpp` | the pack's reader, the encoder, the cut rule and every rule below; C++17 and its standard library only, no ROS header, file, socket or clock: each call is given the time |
| `sdv_scene_send.cpp` | the sender `sdv-scene-send`, in replay form: the command line, the recording, the 50 ms tick on sdvcpp's clock, the sockets |
| `scene_vectors.cpp` | the vector driver the tests drive, never deployed |
| `targets.cmake`, `targets.json` | the two targets ([sdv/cpp/README.md](../README.md), "Package targets") |

## The rules

A cluster shows these values as the truth, so a value that is not known is left out, never guessed. Present bits are
QM-FEED.md's. "Arrival" is the monotonic time a message reached the sender; the last message of each kind counts.

| id | rule |
|---|---|
| S1 | One datagram per 50 ms tick, whatever is missing. The seq counts from 1. The simulated bit is always set and no option clears it. |
| S2 | An age is the tick's time less the message's arrival [ms], at most 65535. It only grows until a new message comes. No ROS stamp is read. |
| S3 | A message in a frame other than `map` is ignored and counted. A route's frame is its goal's alone: in another frame the goal is left out, the lanes count. A value outside the wire's range (a NaN too) makes its field absent and is counted, never clamped; an object's sizes alone saturate, at 1 and 255 dm. |
| P1 | The pose is present while its message is at most 500 ms old. Without it there is no section, no turn, no limit. |
| M1 | The map id is always present: the pack's. The sender does not start when the pack was not made from the map file Autoware runs on. |
| M2 | The speed limit is that of the route's lane the car is on (N3), when the pack gives one. With no route there is none: the lane is not known. The cockpit's overspeed warning does not use it: that app has a fixed limit of its own (`sdv/apps/overspeed-warning/README.md`). |
| N1 | Route state SET and a route: the route id is present, and the turn, street, limit, remaining and arrival may be. In any other state none of them is, but for N2. |
| N2 | State ARRIVED: the route id, and turn 4 (arrive) with distance 0; nothing else. An ARRIVED that came before the route says nothing about it. |
| N3 | The car's place on the route is the nearest point of the centre lines of the route's preferred lanes, taken in route order, never behind the place it had. A piece of a centre line counts only within 60 degrees of the car's heading. The next 50 m of the route are searched first. When the car is not on them, or has no place yet, the first stretch within 5 m counts, and the 50 m after it; with a place it is looked for no further on than 250 km/h since the last place allows. A new route id starts anew; the same id again changes nothing. |
| N4 | More than 5 m from the nearest such point, or a route lane that is not in the pack: no turn, no street, no limit. |
| N5 | The next turn is the first lane after the car's lane that the pack gives a turn. Its distance runs along the centre lines, from the car's place to that lane's start. With no such lane: 4, arrive, and the distance to the goal's nearest point on the last lane. |
| N6 | The street is the name the pack gives that turning lane, cut at a character to 40 bytes. No name, or one that is not UTF-8 or holds a control character: no street. |
| R1 | Remaining distance and time are the message's, with its age. One that arrived before the route did belongs to another route and is left out. |
| R2 | The arrival is the wall clock at the remaining message's arrival plus its remaining time plus the UTC offset, as a minute of the day, rounded down. It is present only beside the remaining values, for a remaining time under a day, and while the kernel does not call the clock unsynchronised. The offset is fixed at the start: an arrival past a change of daylight-saving time is an hour off. |
| T1 | Autoware's seconds are the wall's, unless a `/clock` says otherwise. Where one is published, it must have kept step with the monotonic clock over the last two seconds, within 40 ms, and its last message must be at most 200 ms old. Otherwise the pose's speed and yaw rate are sent as 0, with the car's own speed in the section `speed` for the cluster's comparison with the vehicle feed, and there is no arrival: the reader moves the car on by the speed in wall seconds, and the remaining time is in simulated ones. The remaining time itself stays the message's, in Autoware's seconds; the cluster draws it nowhere. |
| L1 | The path starts at the trajectory's point nearest the car and has a point every 2 m along it, at most 60. Under 2 points there is no path. |
| L2 | The objects are those whose box centre lies within 150 m, nearest first, at most 32. A message with no object in it, or with sound ones beyond 150 m only, gives a section with count 0. |
| L3 | An object's class: Autoware's car, truck, bus, motorcycle and bicycle; any other label is "other". |
| C1 | Over 32 objects the farthest go. Over 1200 bytes or 8 sections, later section types go first, highest first, then the farthest objects, then the far end of the path; never the head. An object left out for its values (S3) counts as cut. Any of this sets the cut bit. The horizons, 60 path points and 150 m, do not. A list cut to nothing goes as a whole, since a count of 0 would say "sees nothing". |

Places in the car frame are worked out from the pose as the datagram carries it, so a reader that turns them back gets the
map's. The lists and the remaining values are sent with their true age however old they are; a reader drops them by its own
bounds.

**Why T1 sends 0 and does not scale.** Scaling needs the rate at this moment and, for the arrival, the rate until the goal. A
measured rate is always the one of the seconds before, and nobody knows the later one: a simulator slows down when its host has
more to do. Speed 0 leaves the car where Autoware last said it was, so it moves in steps with the poses and is never ahead of
them. What is left over is the tolerance: a clock that is 2 % off still counts as the wall's, and a change of the rate is seen
only when it has made 40 ms.

## The sender

    sdv-scene-send --map-file F --pack P --recording R --bind A --to A [--to2 A] --utc-offset-min N [--began-ns T]

`--map-file` is the `lanelet2_map.osm` Autoware runs on. `--bind` and `--to` are IPv4 literals in loopback or RFC 1918,
never names; the port is 7194. `--to2`, off by default, is a second reader of the same bytes: each destination has a
connected socket of its own, and a failure at one is counted and never holds back the other. `--utc-offset-min` is
required, -720 to 840. It needs glibc only.
`--began-ns` is the monotonic clock's time at which the recording began, for one that goes with another program's: a long
recording takes a while to read, and the sender then enters it where that program is by now. Without it the recording begins
when it has been read.

It ends at the first tick that has delivered the recording's last message, or on SIGINT or SIGTERM, with one line of counts.
A refused datagram is known only at the next send, so the last one's refusal is not in the counts. No line holds an address,
a path or a value. Exit status: 0; 1 refused before anything was sent; 2 the command line.

### The recording

JSON lines, in time order, in SI units. `t` is the message's arrival in ms from the start. Each line has exactly the keys
shown; a number may also be the word `"nan"`, `"inf"` or `"-inf"`. A wrong line refuses the whole file.

    {"t":0,"type":"route","frame":"map","uuid":"000102030405060708090a0b0c0d0e0f","lanes":[100,101],"goal":[12.0,38.0]}
    {"t":0,"type":"route_state","state":2}
    {"t":0,"type":"pose","frame":"map","x":-50.0,"y":0.0,"yaw":0.0,"speed":8.0,"yaw_rate":0.0}
    {"t":0,"type":"path","frame":"map","points":[[-50.0,0.0],[0.0,0.0]]}
    {"t":0,"type":"objects","frame":"map","objects":[[1,-20.0,3.5,0.0,4.5,1.8,1.5]]}
    {"t":0,"type":"remaining","distance":95.0,"time":14.0}
    {"t":0,"type":"clock","sim":0}
    {"t":0,"type":"drive","id":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
    {"t":1000,"type":"end"}

An object is `[label, x, y, yaw, length, width, height]`, the label Autoware's number; a route has at most 4096 lanes; `route_state` is the number of
`/api/routing/state` (2 SET, 3 ARRIVED); `clock` is `/clock`'s time in ms, and a recording without it runs with the wall; `drive` names the drive by the SHA-256 of its
CAN log, for whoever plays the two side by side (`sdv/vehicle`), and sends nothing; `end` only says how long the recording lasts.

[onedrive.py](../../sim/onedrive.py) makes a recording of a whole drive in this form from one simulated CAN log, with a made-up road
and its pack ([sdv/sim](../../sim/README.md)). Nothing records Autoware's own topics in this form.

## What this does not show

- Nothing certified, and no ASIL: this is the QM layer, and its loss touches no safety value. There is no timing claim.
- Every value is simulated, and the objects are the simulator's own vehicles, not a perception output.
- That Autoware's messages hold what the recording's lines hold: a drive's recording is made up. The live node has run on
  made-up messages only, and not on the Orin ([its README](../../scenenode/README.md)).
- The car's real lane. Its place is the nearest one on the route's preferred lanes, so in the lane beside them the limit is
  the route lane's. A sender first started on a stretch the route passes twice takes the first pass.
- A car set back along the same route: it has no turn, street or limit until it is past the place it had.
- Anything the pack gets wrong: a turn, a name or a limit is the pack's.
