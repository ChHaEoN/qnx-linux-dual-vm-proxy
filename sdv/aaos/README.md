# sdv/aaos: the AAOS emulator bridge

The bridge moves the vehicle state of an Android Automotive OS (AAOS) image on the PC's Android Emulator from the SDV
stack's KUKSA databroker: speed, gear, steering and the hazard light. It is a reader of the databroker and a writer of
the emulator's fake VHAL only. It writes each value with the reference VHAL's debug `--set`, through one persistent
`adb shell` as root, on the image's `IVehicle/default` service. CarService then derives the driving state (parked,
idling, moving) and its UX restrictions from the speed and the gear; the bridge never sets the driving state itself.

The map, conversions, meta check, command text, and sink's tick and failure logic form a library behind a shell
interface. The tap, file mode, launcher and CLI supply the databroker and adb interfaces. Tests use fakes and do not
show integration with the emulator.

| file | what it is |
|---|---|
| `vhal_map.py` | The map (`ROWS`, `ORDER`, `SOURCES`, `NOT_WRITTEN`), the conversions (`convert`, `OutOfRange`), the command text (`set_command`, `get_command`, the markers, `shell_line` and its character check), the reply rules (`set_outcome`, `get_outcome`, `get_value_kind`) and the meta check (`meta_check`). Pure: no process, no clock. |
| `vhal_form.py` | The two forms, the emulator's (`EMULATOR`) and the board's (`board_form`, from the table `BOARD`), and the SERIAL rule (`serial_kind`, `check_serial`). |
| `vhal_core.py` | The sink (`Sink`): the start checks, `offer`, `maybe_tick` and `tick`, the reconnect path, `source_lost`, `close` and its counters. It drives three interfaces, `Device`, `Shell` and `Clock`, so it runs on fakes in the tests and on the adb interfaces in vhal_sink.py. |
| `vhal_tap.py` | The tap, run in the recorder image: one JSON line per value on stdout. |
| `vhal_sink.py` | The CLI: live mode on stdin and `--from-witness`, with the real adb `Device` and `Shell`. |
| `vhal_launch.py` | The launcher (the tap piped into the sink) and its refusals. |

The map and the sink library use the standard library only.

## The map

| row | VSS source | VHAL property, id | conversion |
|---|---|---|---|
| R1 | `Vehicle.DualVm.Motion.LongitudinalVelocity` (m/s, signed) | `PERF_VEHICLE_SPEED` `0x11600207` | identity |
| R2 | `Vehicle.Speed` (km/h) | `PERF_VEHICLE_SPEED_DISPLAY` `0x11600208` | divided by 3.6 |
| R3 | `Vehicle.Chassis.Axle.Row1.SteeringAngle` (degrees, positive left) | `PERF_STEERING_ANGLE` `0x11600209` | negated (the VHAL's left is negative) |
| R4 | `Vehicle.Powertrain.Transmission.CurrentGear` | `GEAR_SELECTION` `0x11400400` | 0 `GEAR_NEUTRAL`, forward `GEAR_DRIVE`, reverse `GEAR_REVERSE` |
| R5 | the same | `CURRENT_GEAR` `0x11400401` | 0 `GEAR_NEUTRAL`, reverse `GEAR_REVERSE`, forward gear n `GEAR_n` (1 to 9) |
| R6 | `Vehicle.Body.Lights.Hazard.IsSignaling` | `HAZARD_LIGHTS_STATE` `0x11400e03` | false `OFF`, true `ON` |

- The ids, types and units are those of Android's `VehiclePropertyIds` reference and `VehicleProperty.aidl`; the enum
  values those of `VehicleGear` and `VehicleLightState`. Numeric ids go to the shell, never names.
- Gear 0 is always `GEAR_NEUTRAL`, at a standstill too: the bridge never writes `GEAR_PARK`, so after its first write a
  stopped car shows IDLING, never PARKED.
- It never writes `PARKING_BRAKE_ON`; the image keeps its default. Nor any turn signal, `IGNITION_STATE` or the
  rear steering angle: the stack has no writer for them. Acceleration and yaw have no VHAL row.
- A gear above 9 in magnitude, a gear that is not an integer, a NaN or infinite float, or a value beyond binary32 is not
  written: it is counted as out of range, never clamped, and the VHAL keeps the last value written.
- A float is written as the binary32 the VHAL will hold, with the fewest digits that read back as it.
- The bridge maps; it does not filter. There is no deadband, so a speed that is not exactly 0 at a standstill shows
  MOVING.

## The shell

One line per tick holds each changed row's command, each after a marker, and the tick's marker at the end:

    echo; echo __vhb_p 0x11400400; dumpsys android.hardware.automotive.vehicle.IVehicle/default --set 0x11400400 -i 8; echo; echo __vhb_t 2

- The text is made only from numbers, hexadecimal ids and fixed words; no string from the databroker reaches the
  shell, and every line is checked against the characters `[0-9a-zA-Z._ /;$-]` before it is sent.
- The bare `echo` before each marker ends a command's output that lacks its last LF, so a marker always stands on a
  line of its own and is never swallowed by the text before it. The empty line it leaves is skipped.
- The tick's marker carries no exit status: a `$?` there would need `?`, which is outside that set, and each
  command is judged by its output anyway.
- A `--set` succeeded when its output has a line starting `Set property: `. Its failure strings count it as failed;
  other output is logged as unexpected; silence is no success. A trailing CR is stripped first.

## The sink

- **The start** refuses, before any effect it would have: a `--meta FILE` that disagrees with the table (before any adb
  call), no adb at its path, no device with the serial, `adb root` refused (a `user` build), a boot not complete within
  `BOOT_WAIT_S` (300 seconds), no `IVehicle/default` in `dumpsys -l`. Then it asks each row's property with `--get`: one
  the image does not know is named once and never written (the board form refuses instead: see below). An adb call that
  raises instead of answering refuses the start too, naming the call. The sink starts once; a refused start leaves no
  shell open and may be tried again. The CLI starts the sink before it opens the source.
- **The tick**, every `TICK_S` (a tenth of a second): the latest value per source path, values in between coalesced and
  counted, never queued. A row is written only when its converted value differs from the last one sent through the
  current shell, floats compared exactly, in the fixed order R4, R5, R1, R2, R3, R6 (the gear first).
- **A failed write** is counted, logged at most once per row per `FAIL_LOG_S` (10 seconds), and not retried until the
  value changes.
- **No marker** within `ACK_TIMEOUT_S` (5 seconds), or **a shell that ends** (the emulator closed or rebooted, adb
  restarted, a broken pipe): the shell is killed and the sink reconnects every `RECONNECT_S` (2 seconds) by get-state,
  root, the boot and the VHAL check, and a new shell; then every row with a value is written once. An adb call that
  raises on this path is logged as `adb failed` and tried again; the sink does not stop.
- **Output nobody asked for** is logged as unexpected, in printable ASCII (any other character as `?`) and cut to
  `LOG_TEXT_MAX` (200 characters), at most once per `FAIL_LOG_S` for each place it is found. A tick with nothing to
  write reads at most `DRAIN_MAX` (100) such lines and leaves the rest for the next tick.
- **A lost source**: the VHAL holds the last values, and the sink reports "source lost" with the time since the last
  value. It never writes a parked car in their place.
- **The end**: `close` closes the shell and gives the counters per row (written, coalesced, failed, out of range). They
  are local run output, never a record figure.

Every rate, timeout and interval here is a design value.

## The meta check

`vhal_map.meta_check(FILE)` holds the table to the image's
`android.hardware.automotive.vehicle-types-meta.json`: each row's id listed once, its `data_enum` the one the row
assumes, and each enum value the row writes defined with that value. A mismatch refuses the start. The tests run it on a
small stand-in written for them, and on the image's own file when `AAOS_META` names it; without it that test skips.

## The board form

The bridge also drives AAOS built from source and booted natively on a Raspberry Pi 5 (AOSP 17). That form stands
beside the emulator form, never in place of it: `--form emulator` stays the default, and its command text is unchanged.

- **Per-form values.** The VHAL's debug service, the debug command's verbs and flags, the reply strings a command is
  judged by, each row's property id and whether the board supports each row are the form's own. The emulator form's are
  the map's above. In `vhal_form.BOARD` every board value is read on the board over adb (its first reads on its first
  day, its refused-write reads on the next), each with a comment naming the read it came from. They equal the emulator form's, so the
  tests that catch a fallback to an emulator value run on a made-up table whose every value differs. A value unset (None
  or `UNVERIFIED`) refuses the board form, naming it, and the code never falls back to the emulator's. The board's
  values must also be in a fixed character set, since the service, verbs and flags reach the shell.
- **A row the board names unsupported** is named once at the start, never asked and never written, as a row the image
  does not know is on the emulator.
- **The start check** stands in for the meta file: before the first write the sink sends one `--get` per supported row
  and refuses the start, naming the row, when the reply holds neither the board's value mark nor its no-property
  string (the board did not take the form's debug syntax), when it is `No property` (the table names the row
  supported), or when its value is not the row's kind: one value in `int32Values` for an int row, in `floatValues`
  for a float row, written as a number of that kind, with nothing in `int64Values` or `byteValues`. A value line that
  does not end in `}` or holds the board's `failed to set property` is a failure echoing a value and refuses the start
  too. The parser is held by tests on the board's own reply shapes. The check does not hold the reply's `status`,
  its `prop` number, or a failure in other words that ends as a value line does. The reconnect path asks nothing
  again: the first write after a lost shell or the board's reboot is not checked.
- **The meta check** reads the board build's own `vehicle-types-meta.json`, which cannot be had: `--meta FILE` is
  optional for `--form board`. When it is given, the meta check runs as before, on the board's own ids, and the start
  check runs after it all the same.
- **SERIAL** is an emulator's or a device's serial, or HOST:PORT in `adb connect` form (an IPv4 address and a port, or
  `localhost:PORT` for an emulator reached with `adb connect`). Anything else is refused. `--form board` takes an IPv4
  HOST:PORT only. The sink and the launcher take a serial at an IPv4 address only with `--form` named: it may be the
  board, and a forgotten flag must not run the emulator form there. A network serial is connected with `adb connect`
  before anything else is asked, again after `adb root` restarts adbd, and on every try of the reconnect path: the adb
  server may forget a network device after `adb kill-server` or `adb reboot` of the board. The reconnect was read on
  the board: one `adb kill-server` and one reboot, each followed by the sink's reconnect. The reboot
  case relied on the board's address restored by hand before the reconnect, and on `persist.adb.tcp.port`, set for
  that step and cleared after.
- **The route** is the PC's own sink over the boards' switch, which has no uplink, from the PC's own Ethernet port to
  the board; never the home Wi-Fi. No check in the code can tell which network an address is on: that is the
  operator's. The sink's log lines name SERIAL, in this form an address, so a capture of its output is redacted before
  it is kept.

## Where it runs

The bridge never runs beside an exit test, a step-3 run or a record run, and never beside a latency run: only beside a
demo or a lab replay, and never while a CARLA 0.10.0 server runs on Windows. The launcher enforces this rule for the
live mode it starts, once, at its start; the file mode and a sink run by hand make no check: there the
rule, D21 included, is the operator's. No AAOS image material is included.

## The tap

`vhal_tap.py` reads the databroker for the sink. It runs in the stack's recorder image, which already carries
kuksa-client 0.6.0 and grpcio 1.84.0 (the image's own pins; nothing is added to any lock), as the witness runs:

    python vhal_tap.py HOST:PORT

- One kuksa.val.v2 `Subscribe` on exactly the five source paths of the map, with `buffer_size` 500. That buffer is
  neither the witness's 1000 nor the app's and the connector's 100, so a lag the databroker logs for the tap names a
  capacity no gate of the stack reads.
- One JSON line per value on stdout, in the witness's value record shape without its clocks:
  `{"event": "value", "initial": ..., "path": ..., "value": ...}`. The first response of every stream carries the
  databroker's current values; they are written first and marked initial.
- A stream that ends or fails is one line (`stream-ended`, or `subscription-error` with its status name) and is opened
  again after one second (`RETRY_S`), as the twin connector's source does. SIGTERM, SIGINT or SIGHUP ends it with a
  `stop` line. Outside a container a closed stdout ends it at once; in the container its stdout is Docker's stream,
  which does not close when the sink goes, so the launcher stops it.
- It opens no listener and writes nothing to the databroker. It imports nothing of `sdv/aaos`: it runs alone in the
  image.

## The file mode

    python3 sdv/aaos/vhal_sink.py --from-witness FILE [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]

- It replays a finished run's witness log (`vss-witness.jsonl`) with neither Docker nor the databroker, so the VHAL values can be replayed.
- The value records of the map's sources are offered in file order, each when the replay's clock has run its `t` less
  the first record's `t`. Other records, lines that are not JSON objects, other paths and malformed records are skipped
  and counted.
- The witness logs the CAN-fed paths only, so R6 has no source in this mode: each row whose source the file lacks is
  named at the start and never written.
- A file that cannot be read, or holds no value of a source, is refused before any adb call. After the last record one
  more tick writes the last values, and the VHAL holds them.
- It makes no check of what runs beside it: in the file mode the rule of where the bridge runs, D21 included, is the
  operator's.

## The launcher

    python3 sdv/aaos/vhal_launch.py --beside demo|lab [--serial S] [--adb PATH] [--meta FILE] [--instance K]
                                    [--per-tick-shell] [--print]

`vhal_launch.py` runs in WSL. The sink starts first; once its start checks have passed, the launcher starts one
container, the tap, and pipes its stdout into the sink, an OS pipe between two of its own child processes, never
through PowerShell. `--print` prints the same pipe as one bash line and starts nothing. The line is for reading, not for
running by hand: run so, the tap starts before the sink's checks, a tap whose sink has ended stays subscribed, and no
check of the rule is made when it is run.

- **The tap's container.** The recorder image by its ID: the tag is read from `sdv/stack/images.json` and the ID from
  Docker by that tag; nothing is built or pulled (`--pull never`). The stack's own flags, with every capability dropped,
  no-new-privileges, a bounded log and a memory cap equal to its swap cap, plus a read-only root and the host user, as
  the twin connector runs. `--network host`, where the databroker listens on 127.0.0.1, with no published port. One
  mount, the tap file, mounted read-only. `--rm`, the name `sdv-aaos-tap`, and the label `sdv.aaos.tap` with a random
  word drawn for each launch, which marks the container as this launcher's own.
- **The port.** The stack's 55555, or a fleet instance's 55560 + K with `--instance K` (K 0 or more).
- **The sink starts first**, with `--ready-fd N`: it writes one byte on that pipe once its start checks (adb, the
  device, root, the boot, the VHAL) have passed. A sink that refuses starts no container.
- **What it refuses**, each before anything starts: anything but Linux; a `--beside` other than `demo` or `lab`; root;
  no `docker` or no `tasklist.exe` on the path; a Windows process whose name starts with Carla, or a `tasklist.exe`
  read that fails or lists nothing (D21); a process of an exit test (`stack.py exit-test`), a step-3 run (`step3.py`),
  a record run's tooling (an argument `--record`) or a QEMU guest (`qemu-system-*`: a latency run, or a step-3 guest
  run); a container already named `sdv-aaos-tap`; a databroker outside the host's namespace (the dumpfile feed); no
  recorder image.
- **The checks are made once, at the start.** A replay meant to become a record looks like a demo replay to them, so
  `--beside` is the operator's word for what the bridge runs beside.
- **The end.** SIGTERM, SIGINT and SIGHUP are passed on to the sink and the tap as SIGTERM; a signal before the tap
  starts means it never does. The launcher waits for the sink, then stops the tap; a tap container still there is
  stopped and removed by its ID, found by its own label, never by the name. Its exit status is the sink's, or 1 when
  the sink ended with 0 but the tap had ended by itself with another status.

## The CLI

    vhal_tap.py's lines | python3 sdv/aaos/vhal_sink.py [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]

`vhal_sink.py` uses the standard library only, in WSL's own `python3`. It drives `vhal_core.Sink` on the real adb.

- **The live mode** reads the tap's lines on stdin, after the sink's start checks have passed. A value is offered; a
  `stream-ended` or `subscription-error` line is the source lost; the end of stdin writes what is pending,
  reports the source lost and ends the run. Other lines are skipped and counted. A terminal on stdin is refused.
- **The real adb.** `adb -s SERIAL` (adb.exe through WSL interop; `--adb`, else `SDV_AAOS_ADB`, else `adb.exe` on the
  path; the serial `emulator-5554` by default): `get-state`; `root`, then `wait-for-device` and `shell id -u`, which
  must answer 0; `getprop sys.boot_completed`; `dumpsys -l`. The persistent shell is `adb -s SERIAL shell` with pipes,
  its output cut at each LF by a reader thread. `--per-tick-shell` takes the fallback instead: one
  `adb -s SERIAL shell "<line>"` per tick.
- **The end.** SIGINT, SIGTERM or SIGHUP closes the shell, and the counters are printed on stdout: local run output,
  never a record figure. A signal during the start refuses it. Exit 0 at the end of a run, 1 on a refusal, 2 on a
  usage error.

## Integration limits

The tap, file mode, launcher and CLI above implement `Device` and `Shell` over `adb.exe`. Their tests use fakes;
they do not show the numeric `--set`, a negative value after `-f`, WSL interop and its line ends, each row's support,
the driving state, or reconnect after an emulator or adb restart.

## Tests

[tests/test_sdv_aaos.py](../../tests/test_sdv_aaos.py) holds the library with the standard library and pytest only, on Windows
and in WSL alike. It holds the map against a table written from its sources, each conversion and refusal, the command
text to the byte and its character set over a seeded corpus, the meta check on
[tests/fixtures/aaos/types-meta-standin.json](../../tests/fixtures/aaos/types-meta-standin.json) and on tampered copies
of it, and the sink on a fake adb whose shell answers each line from a script: synthetic replies retaining the
protocol success and failure prefixes, the failure strings, silence, a trailing CR, output with no LF at its end,
an EOF, a hang, a broken pipe and adb calls that raise, on a fake clock. Each failure row has a test.

[tests/test_sdv_aaos_board.py](../../tests/test_sdv_aaos_board.py) holds the board form the same way: the forms
against a made-up board table whose every value differs from the emulator's, each unset or bad value refused, the SERIAL
rule, `adb connect` on an injected runner, and the sink's reconnect after `adb kill-server` or `adb reboot` on a fake
network device. It holds the board's reply shapes as well: a `--get` whose value mark stands on a later line takes the
row as known, a reply holding neither the value mark nor the no-property string refuses the start, and a reply string
of spaces only refuses the board form.

[tests/test_sdv_aaos_tap.py](../../tests/test_sdv_aaos_tap.py) holds the tap and CLI the same way. The tap runs on fake grpc and
kuksa modules; the live and file modes run on a scripted stdin and a small witness log written in the test, on a fake
clock, and end to end on the real `Sink`. The real adb runs on an injected runner and a child Python process standing
for `adb shell`; adb itself is never run. The launcher's line is held to the word against `stack.py`'s flags and
`images.json`, each refusal has a test, and with a stub `docker` and `tasklist.exe` on the path `--print`'s line is read
as text and no container starts. The run path runs on fake processes: the sink first, the tap only after its checks,
the clean-up by the launch's label, and the signals passed on.

## What this does not demonstrate

- **Anything on the emulator.** No test runs adb or starts the emulator or a container; the numeric `--set`, a negative
  value after `-f`, the persistent shell through WSL interop and each row's support on the image remain unverified.
- **Anything on the board beyond the board form's runs.** Read on the board: the board form's start check and the file
  mode, the live mode beside a demo replay, and the sink's reconnect after one `adb kill-server` and after one reboot.
  Not every term of the file-mode run and the live-mode run was read; what was not is not claimed. Not shown: that every
  value arrived, the hazard ON, any other row or recording, more than one reconnect of each kind, or a reboot without
  the board's address restored by hand.
- **A real head unit or a vehicle network** behind the VHAL: the image's back end is the emulator's fake one.
- **That the image behaves as a production AAOS build**: it is a `userdebug` SDK image.
- **That every value reached the VHAL**: values are coalesced by design, and a write's success is the debug command's
  own report.
- **Any timing**: no latency, rate or frame of the bridge, adb or the emulator.
- **Any partition between AAOS and QNX, any GPU partitioning, or any safety property.** Everything runs on the PC, or on the PC and the Pi 5 in the board form; the QNX monitor is not in
  the path, and the UX restrictions are a UX policy, not a safety mechanism.
- **That the map is complete**: it holds the six rows above, for the stack's own signals.
