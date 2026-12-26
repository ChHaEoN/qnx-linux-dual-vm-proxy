# sdv/showall: the whole vehicle on one PC

One command plays a recorded drive through the vehicle's software on this PC and shows every part on one page: the CAN
replay, the databroker, the instrument cluster, the cockpit's vehicle bridge, the Display, the hazard app with its
updater, and the twin. No board and no cloud account is used.

What this does NOT demonstrate: any board, QNX, Android, AWS, a network between machines, a signed release, or any
timing. The vehicle's values come from a simulated drive. The table below says it per tile.

## Run it

In WSL Ubuntu-24.04, from the repo's root:

```
python3 sdv/showall/showall.py up --consent
python3 sdv/showall/showall.py check --wait 300
```

`--consent` is the user's yes to the drive data, the cockpit's settings and link, the settings from the twin and the recorder. Without it nobody was asked: the
tiles that need it say "no consent (never asked)", and the update still works. `showall.py consent give` and
`showall.py consent withdraw` change it while it runs.

Then open `http://127.0.0.1:8090/` in a browser on the same PC (made for 1920x1080). The other commands:

```
python3 sdv/showall/showall.py ask 1.0.0      the twin asks the vehicle for that version of the hazard app
python3 sdv/showall/showall.py ask-setting distance miles                          the twin changes a cockpit setting
python3 sdv/showall/showall.py ask-setting temperature 24 --cockpit-then 20        the car changes it too, right after
python3 sdv/showall/showall.py cockpit distance km                                 somebody in the car changes it
python3 sdv/showall/showall.py down           stop and remove everything
```

`check` names every tile as live or missing with the reason, and exits 1 when one is missing. `up --no-update` leaves
the hazard app at 1.0.0. `up --recording DIR` plays another recording of `sdv/sim` (one with a `sigsim.log`).
The default is the moderate-stop recording of the updater's drill ([sdv/drill](../drill/README.md)); with another one 1.0.0
and 2.0.0 may do the same.

## What happens

The drive plays in a loop. Once it gives a speed, the twin asks for version 1.0.0 of the hazard app, and after one whole play for
2.0.0. `up` waits for that speed, since the updater refuses a request that comes before any drive. The request goes from the twin over MQTT to the connector, through the spool to the updater, which changes the
container; the result comes back the same way. The recording brakes moderately: 1.0.0 leaves the hazard lights off
there, 2.0.0 turns them on, and the cluster and the cockpit tile show it.

The hazard app is not in the vehicle's default set, since UN R48 lets no application switch the hazard lights on for a hard
braking ([why](../apps/hard-brake-hazard/README.md)). `up` still asks for it, because it is the example that shows an
update from the request to its result: starting this tool is what asks. It runs on the PC with a recording and switches
no lamp; `down` removes it.

A databroker that ends is started again, and the CAN provider replaced with it ([`sdv-stack-keeper`](../cpp/keeper/README.md)); `up` says
so when that program is not built. The recorder of the stack is not started again: it ends with the stack's start (`up --standing`,
[`sdv/stack`](../stack/README.md)), and the witness keeps the newest values in two files of a bounded size.

Beside the CAN frames plays a drive state that `sdv/sim/onedrive.py` makes up from the same recording: engaged when the
car first cruises, "take over now" at its hardest braking, manual after the stop. The cluster and the Display show it.
No Autoware ran and nobody was asked to take over.

The cluster also shows the street of that drive: the road, a turn, a parked truck, a car ahead and the arrival.
`onedrive.py` makes all of it up; it is no map of a place and nothing was perceived. `sdv-scene-send` sends it, and
`cluster-scene-pc` draws it with Mesa on the CPU, smaller than the cluster's own frame. The page lays the cluster's
picture over it, as the two windows lie on the Pi 4; two pictures of one moment are not matched exactly. When the
street stops, the cluster covers it with its own road and says ASSIST VIEW UNAVAILABLE.

`up` says so when it has no drive state or no street: `sdv-drive-state` or `sdv-scene-send` is not built,
`onedrive.py` refuses the `--recording`, or `g++` or the headers and libraries of EGL and OpenGL ES 3 are missing
(`SDV_SCENE_GL_CFLAGS` and `SDV_SCENE_GL_LIBS` name them, as for the scene's tests). Each start of the replay is one
loop of forty plays, and both start at the loop's first frame; nothing sets them right later.

## A setting from the twin

`ask-setting` writes one wish into the twin. It goes over MQTT to the connector, which hands it to the cockpit agent;
the agent decides it by its rule (`sdv/aaos/cockpit_rule.py`) and writes it to the cockpit. The connector then reports
the new value and clears the wish, so that it cannot come back later. The tile "Setting from the twin" shows each step.

- **The car must stand.** The agent carries out a wish only while the databroker's fresh speed and gear say that the car stands. The command
  therefore parks the car: it stops the replay, plays the drive's still end, in which the speed is 0 and nothing changes, over and over, waits until the
  databroker says so, asks, and starts the drive again after the decision, also when the command is stopped or its terminal is closed.
  After a `kill -9` of it the car stays parked until the next `ask-setting` ends. The page's note says so meanwhile. With
  `--driving` the car is not parked: a wish that meets a moving car is refused, and the tile shows "refused: the car was moving".
- **The cockpit wins.** With `--cockpit-then` the same setting is changed in the car right after the twin wrote its
  wish. The agent leaves the car's value, and the wish is cleared with that reason. A change made in the car after a
  wish was applied stays too: the twin follows it.
- The connector sends cockpit values at most once a minute, so a change can take some minutes to come round. It also
  sends no more than ten shadow messages in five minutes, and a setting uses some of them: the next report of the twin's
  state can then wait, and the "Digital twin" tile's values grow older meanwhile. The clear
  of a wish waits in the same way. Both tiles then say when the next message can go.

This does not show the cloud's own command (`twinctl.py cockpit-desired`), the service's time stamps, which
`twin_local.py` makes as we read them in its documentation, or Android taking the write.

## Reading the page

Beside "live" each tile says how old what it shows is. The tiles do not change at the same moment:

- The cluster's hazard lamp blinks, as a car's does, so a still picture can catch it dark. The line under the picture says
  what the cluster's feed holds. Its picture also follows the feed by the frame's age.
- The twin's state is the connector's `vss` report, sent at most once a minute. A hazard that begins and ends between two
  reports never appears there. The telemetry batches carry every sample, so the chart beside it shades the hazard.
- When the vehicle's connection to the broker ends, both twin tiles say at once that the vehicle is offline, and how: it ended its
  connection, or the link was lost. The broker's own log tells the two apart. When the log cannot be read, or says something of the
  vehicle that is not known, the row "Vehicle" says "unknown" and for how long, and never keeps the last word.
- The words at the top right name the last change: the twin's request, the update, the hazard lights.

## The tiles

| tile | what runs | what it does not show against the real boards |
|---|---|---|
| Recorded drive | python-can's player on `vcan0` | a car, CAN hardware, Autoware driving |
| Vehicle signals | `sdv/stack`: the databroker and the CAN provider in their containers | the Orin: this is the PC's processor and its images |
| Instrument cluster | `sdv/cluster`: `cluster-pc`, the cluster program with a display in memory, and its feeder; `cluster-scene-pc`, the street under it; `sdv-car-state` when it is built | QNX, the hypervisor, the Pi 4, its GPU and its screen; the driving mode, the takeover and the street are made up |
| Cockpit (stand-in) | `sdv/aaos`: the vehicle bridge, the cockpit agent and the app's status sender | Android, the VHAL, the cockpit app, a screen or touch: `standin_adb.py` answers in their place |
| Display dashboard | `sdv/display`'s service and page, fed by `sdv/apps/vehicle-view`'s core | the Orin's egress, a second machine; the driving mode and the takeover are made up, and the media panel is the page's own |
| Hazard app and updates | `sdv/ota/ota_lite.py` and the app's containers | a registry, a pull, a signed release, the updater as a unit |
| Received by the twin | the twin connector's image, and a local mosquitto over mutual TLS | AWS: its rule, its stream, its table and its limits |
| Digital twin | the documents `twin_local.py` keeps, in short; the link opens `sdv/cloud/twin_view.py`'s whole page of them | the shadow service, the releases, the history, the alarms, a login |
| Setting from the twin | the connector's downlink, the cockpit agent with `--downlink apply` | the cloud account, Android's car service: the write ends in `standin_adb.py` |

The claim bridge and the safety monitor are not here: the default stack does not run them.

## Files

| file | what it is |
|---|---|
| `showall.py` | the commands; its docstring has the refusals and what `up` makes |
| `page_server.py` | the page's server, the tiles' table, and the rule for live or missing |
| `twin_local.py` | the shadow stand-in beside the broker, and the runs of `twin_view.py` |
| `standin_adb.py` | an `adb` that is no device |
| `view_feed.py` | the cluster's feed as the Display's `telemetry.json`, and its hazard value for the page |
| `static/` | the page |

Everything is made under `~/.cache/sdv-showall` and `/dev/shm/sdv-showall`, with the two files `/dev/shm/cl-scene-*`, and removed by `down`. Every listener is on
127.0.0.1. `up` refuses when another stack, updater or vehicle bridge runs on the PC, when somebody listens on one of its ports, or when a process holds
one of the two `cl-scene-*` files in `/dev/shm`: it names the process, which is to be ended first. A file that a cluster left at its end, and that
no process holds, `up` removes; for one of another login it says that its owner can remove it. It needs Docker, gcc, make,
openssl, the sim venv (`~/sdv-sim-venv`), the client's wheels (`app-wheels` in `SDV_CACHE`, `~/sdv-cache` without it), a recording, `sdv-out`
(`sdv/vss/generate.py`) and the images in the local store, with the recorder's source in the stack's cache.

Right after a `down` the databroker's port is held for up to a minute by its own closed connections, where it had the host's network. `up` says so and waits
that time out.

`up` downloads nothing itself and answers the stack's image pulls from the local store. One thing may be fetched: the
stack builds its two local images, and where Docker's build cache does not hold them, those builds get their locked
Python packages, pinned by hash, from the package index.
