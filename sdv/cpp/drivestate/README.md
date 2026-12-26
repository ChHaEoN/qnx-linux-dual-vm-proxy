# sdv/cpp/drivestate: sdv-drive-state

One of the cluster feed v2's producers: the engagement and the takeover level, from Autoware's own states to the Orin's
loopback databroker, where the cluster's feeder reads them. Two parts:

    Autoware -> sdv_drive_node (sdv/scenenode, in its ROS image) -> lines on a pipe -> sdv-drive-state (the host) -> databroker

`sdv_drive_node` only turns messages into lines. Every rule of what the cluster is told is here, in `drive_core`.

| path | type | what is written |
|---|---|---|
| `Vehicle.DualVm.DriveState.Engagement` | uint8 | 0 manual, 1 engaged, 2 ending |
| `Vehicle.DualVm.DriveState.TakeoverLevel` | uint8 | 0 no request, 2 take over now |

| file | what it is |
|---|---|
| `drive_core.hpp`, `.cpp` | the rules D1 to D6; each call is given the time |
| `drive_lines.hpp` | the reader of one line |
| `sdv_drive_state.cpp` | the program: the lines, the ticks, the databroker |
| `drive_clear.hpp`, `.cpp` | the call that gives a path no value |
| `drive_vectors.cpp` | the tests' driver of the rules, never deployed |
| `drive-state-start.sh` | the start line on the Orin |

## Rules

- **D1. No value until it is known.** The heartbeat (`/api/system/heartbeat`), the operation mode (`/api/operation_mode/state`)
  and the MRM state (`/api/fail_safe/mrm_state`) must each have come. Until then neither path is written.
  The vehicle's report of who controls it (`/vehicle/status/control_mode`) is used where it comes, and none is needed for a value.
- **D2. No value where Autoware does not run**, but for a standing request (D4). After 300 ms without a heartbeat, three of its
  periods, neither path is written: one lost heartbeat ends nothing. The heartbeat that ends such a silence does not bring the
  old states back: both must come anew.
  **An engagement of 1 that was written before is taken back** at the first tick without a value: its path is given no value, once,
  or at each tick until the databroker has taken it. So the end of an engagement does not wait for the feeder's age bound. It says that
  the state is not known, and neither that a driver has the car nor that one is asked for. An engagement of 0 and the level are left to age.
- **D3. UNKNOWN, or a constant the messages do not define, is no value**, but for a standing request (D4). What D2 says of an
  engagement of 1 holds here too.
- **D4. The takeover.** An MRM state other than NORMAL is a request when Autoware drives (its mode is AUTONOMOUS and no
  driver has the car), or did until at most 300 ms before: the topics have no order, and the stack's own change to STOP may come
  first. The engagement is then 2 and the level 2. An MRM state other than NORMAL while Autoware does not drive, as at a start, is no
  request, and none while a driver has the car.
  **A request ends only when the MRM state is NORMAL, or a driver or operator has the car**: the vehicle reports MANUAL, or the
  mode is LOCAL or REMOTE. Nothing else ends it: not Autoware's control that goes off alone, not a report NO_COMMAND, DISENGAGED or
  NOT_READY, not an interface that falls silent, not the stack's own STOP, not a state that is UNKNOWN, not Autoware's end, and not
  a new Autoware, whole or one node of it, that starts with the MRM state still other than NORMAL. In each of these nothing has
  said that a driver has the car, and to ask for one is the smaller harm. It ends with this program too.
- **D5. Otherwise** the engagement is 1 with AUTONOMOUS, Autoware's control enabled, no transition and no driver who has the car,
  and 0 without; the level is 0; but for D6.
- **D6. No value for an MRM with no driver.** The MRM state is other than NORMAL, no request stands, and no driver has the car: the
  mode is STOP, and this program did not see the stop begin (it started later), or it began outside AUTONOMOUS. Nobody is known to
  be at the wheel, so "manual" would be wrong, and nothing says that a request was ever made. The cluster draws a state that was
  never there as manual, without a mark, so the driver does not see this difference
  (GAP14 of [the safety analysis](../../../docs/fusa/three-boards-safety.md)).

Level 1 ("a request is coming") and the time left are never written: no state of Autoware's says either. The feeder makes a
value older than 300 ms absent, and the cluster then shows no drive state.

**Why the engagement is 2 for as long as the request stands.** The cluster draws a manual state for engagement 0 whatever the
level is, so with 0 the red request would disappear when the stack itself changes to STOP, with nobody at the wheel.

## Who has the car

`Drive::driver_has()` in `drive_core.cpp` is the one place that says so: the vehicle's last report is MANUAL, and Autoware has not
said since that its control is on; or the mode is LOCAL or REMOTE. Autoware's word that its control is on makes an earlier MANUAL
void for good, so no report from before a request can end it, also when the report AUTONOMOUS was lost. A silence of Autoware's takes the mode away (D2) and not the
report, which is the vehicle's own word. Read in Autoware's own sources, at the versions of the two images used here (Autoware
1.9.0 and 2.1.0, whose autoware_universe packages are 0.52.0 and 0.53.0; the lines named are the same in both):

- The AD API's documentation, "Operation mode" (autoware-documentation at `65d9fff7`,
  `docs/design/autoware-architecture-v1/interfaces/ad-api/features/operation_mode.md`): the vehicle is under Autoware's control
  or under direct control, by steering wheel and pedals. `is_autoware_control_enabled` says which. `mode` only names the
  command used while Autoware's control is on. LOCAL is a joystick nearby, REMOTE an operator far away, both under Autoware's control.
- `control/autoware_operation_mode_transition_manager/src/node.cpp`: `getCurrentControlMode()` is true for the vehicle's
  `ControlModeReport` AUTONOMOUS, AUTONOMOUS_VELOCITY_ONLY or AUTONOMOUS_STEER_ONLY, and `publishData()` sends it as the flag. The
  mode is not changed by a driver who takes the wheel after the engagement is complete: it stays AUTONOMOUS, or STOP, with the
  flag false and no transition. During a transition, `processTransition()` calls the same event an override and cancels the transition.
- `system/autoware_mrm_handler/src/mrm_handler/mrm_handler_core.cpp`, `updateMrmState()`: an MRM begins only while the vehicle
  reports AUTONOMOUS, and its state goes back to NORMAL only when the fault is gone, not when a driver takes the car. So
  the MRM state alone cannot end a request.
- `is_autoware_control_enabled` cannot end one either. It is false for NO_COMMAND, DISENGAGED and NOT_READY as for MANUAL, and the
  transition manager says false when it alone starts anew, until the vehicle's next report. `on_control_mode()` in
  `system/autoware_command_mode_decider/src/command_mode_decider_base.cpp` calls only a change to MANUAL an override. Neither node has a timeout on
  the report: an interface that falls silent changes nothing.

What each source gives, and what ends a request there when a driver takes the car:

| source | the vehicle's report | what ends the request |
|---|---|---|
| `sdv_drive_node` beside Autoware, on a vehicle whose interface reports it | `/vehicle/status/control_mode`, again and again | MANUAL; LOCAL or REMOTE; NORMAL |
| the same beside CARLA, by Autoware's bridge (0.10.0) or CARLA 1.0's own interface | always AUTONOMOUS: the simulator has no wheel to take | LOCAL or REMOTE, by the AD API's service; NORMAL |
| `sdv/sim/onedrive.py`'s recording, which `sdv/showall` plays too | MANUAL at the start and when the driver takes the car | MANUAL |
| a recording without `control` lines, or a vehicle whose interface never reports MANUAL | none | LOCAL or REMOTE; NORMAL. A driver at the wheel does not end it |

So on a vehicle of the last row the request stays red for a driver who has taken the wheel, for as long as the fault lasts
(GAP15 of the safety analysis). With the MRM state NORMAL, control that is off is still manual (D5), whoever has the car.

## The lines

One JSON object a line, with exactly these keys; `t` in ms, never going back:

    {"t":1000,"type":"heartbeat"}
    {"t":1000,"type":"mode","mode":2,"control":true,"transition":false}
    {"t":1000,"type":"mrm","state":1}
    {"t":1000,"type":"control","report":1}     the vehicle's ControlModeReport; a source that has none leaves it out
    {"t":9000,"type":"end"}                    a recording's last tick; the node never writes it

A line of any other form, one that goes back in time or, live, one from the future ends the program with status 1: the two
parts are built together, so it is a fault and not weather. The cluster then has no drive state.

**The node, this program and the recording come from one tree.** A program from before the `control` line refuses it and ends, so
it is deployed before or with the node's image, never after. A recording from before it, or a bag without
`/vehicle/status/control_mode`, plays, and a request in it stands until NORMAL, LOCAL or REMOTE: make the recording again.

## Running it

    sdv-drive-state live [--databroker 127.0.0.1:PORT]
    sdv-drive-state replay --recording F [--databroker 127.0.0.1:PORT]

It publishes both paths every 100 ms, the level before and after the engagement (only after it where the level falls), so
that no reader finds an engaged state without a level as young as it, or a request without its level. `live` takes a line's `t` as this host's monotonic clock: a line that lay in the pipe is as
old as it is. When the node ends, `live` ends too and writes nothing more, a standing
request included: Autoware can end without the node, which is a container of its own. A failed publish leaves out the rest of its tick
and gives its channel up. stdout has one JSON line per change of the state.

After an outage the cluster can show a request that is over. This needs a whole request to come and end while every write
fails: the engagement is then written first, and beside it the level is missing or too old. A feeder that reads between the two
writes sends an engagement of 1 without a level as level 2, and the cluster keeps the takeover until manual. It errs to the side of asking.

The databroker needs a second catalogue beside the generated one, `--vss <generated>,`[drive-state.json](../../vss/drive-state.json):
no generated catalogue holds the two paths. `sdv/stack/stack.py` starts its databroker on both. The feeder asks for the two only
with `--drive-state` ([feed.py](../../cluster/feed.py), [cl-feed](../clfeed)), since one unknown path fails its whole read.

`drive-state-start.sh` is the pipe's reading end under `taskset`; the node is started by its image ID with its stdout piped
to it ([sdv/scenenode](../../scenenode/README.md)).

## What this does not show

A run beside Autoware: the tests' lines are made up, in the order Autoware's interface describes. Whether Autoware publishes
what D4 expects when a fault ends a drive, or a driver takes the car, is not shown. Nothing here asks anybody to take over: it is a display's input, not a
safety function, and not certified. No timing of anything.
