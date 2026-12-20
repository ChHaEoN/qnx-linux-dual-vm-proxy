# sdv/aaos: the AAOS bridge, emulator form and board form

The bridge moves the vehicle state of an Android Automotive OS (AAOS) image on the PC's Android Emulator from the SDV
stack's KUKSA databroker: speed, gear, steering and the hazard light. It is a reader of the databroker and a writer of
the emulator's fake VHAL only. It writes each value with the reference VHAL's debug `--set`, through one persistent
`adb shell` as root, on the image's `IVehicle/default` service. CarService then derives the driving state (parked,
idling, moving) and its UX restrictions from the speed and the gear; the bridge never sets the driving state itself.
The same bridge has a board form beside the emulator form, for AAOS built from source on a Raspberry Pi 5 (see
[The board form](#the-board-form)).

The map, conversions, meta check, command text, and sink's tick and failure logic form a library behind a shell
interface. The tap, file mode, launcher and CLI supply the databroker and adb interfaces. Tests use fakes and do not
show integration with the emulator.

| file | what it is |
|---|---|
| `vhal_map.py` | The map (`ROWS`, `ORDER`, `SOURCES`, `NOT_WRITTEN`), the conversions (`convert`, `OutOfRange`), the command text (`set_command`, `get_command`, the markers, `shell_line` and its character check), the reply rules (`set_outcome`, `get_outcome`, `get_value_kind`, with `VALUE_FIELDS` and `OTHER_VALUE_FIELDS`) and the meta check (`meta_check`). Pure: no process, no clock. |
| `vhal_form.py` | The two forms, the emulator's (`EMULATOR`) and the board's (`board_form`, from the table `BOARD`), and the SERIAL rule (`serial_kind`, `check_serial`). |
| `vhal_conformance.py` | The conformance check (`check_device`, `subjects`, `run_verdict`, `report`, the CLI `main`): VTS-style checks C1-C7 of the six rows and the cockpit table's entries over adb, through an injected runner. |
| `vhal_core.py` | The sink (`Sink`): the start checks, `offer`, `maybe_tick` and `tick`, the reconnect path, `source_lost`, `close` and its counters. It drives three interfaces, `Device`, `Shell` and `Clock`, so it runs on fakes in the tests and on the adb interfaces in vhal_sink.py. |
| `vhal_tap.py` | The tap, run in the recorder image: one JSON line per value on stdout. |
| `vhal_sink.py` | The CLI: live mode on stdin and `--from-witness`, with the real adb `Device` and `Shell`. |
| `vhal_launch.py` | The launcher (the tap piped into the sink) and its refusals. |
| `vhal_orin.py` | The Orin form's launcher: the adb server's container, the tap and the sink on the Orin, and its refusals (the route among them). |
| `adb_image.py` | The adb tool image's recipe (`render`, `check`), `save` on the PC and `verify --loaded` on the Orin. |
| `adb_image.json` | The adb tool image's pins: the Debian snapshot, adb's version, the user, and the image's ID and config digest (pinned from the image built on the PC). |
| `adb.Dockerfile` | The adb tool image's recipe, rendered from the pin file and the stack's base. |
| `orin-adb` | The wrapper the sink runs as adb on the Orin: `docker exec -i sdv-aaos-adb adb "$@"`. |
| `cockpit-app/` | The cockpit app: an Android project (Kotlin, Android Views) that shows the VHAL's values and the Orin's status, and writes the cockpit table's settable rows from a settings screen; see [The cockpit app](#the-cockpit-app). |
| `app_status.py` | The Orin-to-app status's sender (`read_status`, `read_link`, `broadcast_argv`, `send`, the CLI `main`): the OTA status and `cockpit_link` as one explicit broadcast to the app over adb; see [The cockpit app](#the-cockpit-app). It is the reference, never deployed: the deployed sender is the C++ binary `sdv-app-status` (sdv/cpp/appstatus/, the same options and exit codes), held byte for byte to it on tests/test_sdv_aaos_app_status.py's cases. Two held differences on those cases: its `--help` text and its usage line past `usage: sdv-app-status [-h] --serial SERIAL` are its own, where argparse wraps both at the terminal's width; and its JSON reader refuses a file nested deeper than 64, which the reference reads. It also takes `--sources`; sdv/cpp/appstatus/appstatus_core.hpp lists every other difference. |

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
  are run output, never a figure of a result.

Every rate, timeout and interval here is a design value.

## The meta check

`vhal_map.meta_check(FILE)` holds the table to the image's
`android.hardware.automotive.vehicle-types-meta.json`: each row's id listed once, its `data_enum` the one the row
assumes, and each enum value the row writes defined with that value. A mismatch refuses the start. The tests run it on a
small stand-in written for them, and on the image's own file when `AAOS_META` names it; without it that test skips.

### The conformance check

[vhal_conformance.py](vhal_conformance.py) checks our own VHAL rows in the manner of VTS: the six rows R1-R6 of
`vhal_map.ROWS` and the twelve entries of `cockpit_table.ENTRIES`, taken by import at each run, so an entry added to
either adds its checks. It sends one `cmd car_service get-carpropertyconfig` per property id and judges, per row:

- **C1** listed: exactly one `Property:` line, of the row's own id (never a prefix of another).
- **C2** `valueType`, **C3** `access` (the property's and each area's) and **C4** `changeMode`: the row's own fields for
  R1-R6; INT32, BOOLEAN or FLOAT by the entry's kind, READ_WRITE and ON_CHANGE for a cockpit entry.
- **C5** areas, compared as sets: a global property has area 0 only; HVAC_TEMPERATURE_SET has the table's five areas.
- **C6** range, for the cockpit entries: an enum's or a bool's configArray, as a set, equals the table's allowed codes.
  The temperature's configArray must be well formed: 3 or 6 ints, each triple (Celsius, then Fahrenheit) a low, a high
  and a step in tenths of a degree, with the step above 0, the low below the high and their span a multiple of the
  step. Its first triple is the vehicle's grid. An area's `f min` and `f max` must equal the grid's ends as binary32,
  unless both are 0.0 (no limits; not judged). C7 then reads and steps a temperature by the vehicle's grid, taken from
  the same reply, and is UNRUN, with nothing read or set, when there is none or the area's limits disagree. The range
  of R4-R6 is C7 over every value the row writes.
- **C7** round trip, read with `cmd car_service get-property-value`: R1-R6 are set with the bridge's own debug `--set`
  text (`set_command`) to design values (0.0, one positive and, for R1 and R3, one negative) or to every value in
  `Row.writes`, each read back; a settable cockpit entry is set to another allowed value with
  `cmd car_service set-property-value <id> <area> <value>` and read back. In both cases the first value is set again
  and read back, also when the run breaks off after a set. A set that cannot be judged leaves C7 UNRUN, whatever the
  read-back shows. A report-only entry (speed display units, the rear temperatures) is read and checked, never set.

Each check is PASS, FAIL or UNRUN. UNRUN means a reply that cannot be judged: empty, a non-zero exit, `No property`
or text not of the reply's form. The run is PASS only when every check is PASS; any FAIL makes it FAIL; otherwise it
is INCOMPLETE. The CLI exits 0, 1 or 2. Its report holds the row, the check and the verdict, and on a FAIL the expected
and the printed field, cut to `LOG_TEXT_MAX`. It holds no timestamp, sample rate or other timing. Every adb call is an
argv list passed to an injected runner, never a shell string, and each shell argument is held to the map's character
set. The serial is checked by `vhal_form.check_serial`; a network serial's connect must answer with that serial.
`--out` is refused inside a git work tree or when it cannot be made, before any adb call.

A value line is read in both shapes `cmd car_service` prints: API 35's `Status:` and Android 17's `SystemStatus:`
followed by `VendorStatus:`. The status judged is `Status:`'s or `SystemStatus:`'s name; `VendorStatus:` is not
judged. On Google's stock Android 17 image under Cuttlefish, HVAC_TEMPERATURE_SET's configArray gives the
cockpit table's `TEMP_GRID` range; the Android 15 emulator's differs. C6 judges the vehicle's grid for form and asks nothing of `TEMP_GRID`,
which stays the cloud's offer, so C6 passes there when the config is well formed and its area limits agree. The check
does not change the table.

[tests/test_sdv_vhal_conformance.py](../../tests/test_sdv_vhal_conformance.py) runs it on a fake runner that answers from
[tests/fixtures/aaos/conformance](../../tests/fixtures/aaos/conformance/index.md). The cockpit replies there keep the
form the emulator image printed; their timestamps are written as 0. The R1-R6 replies are hand-written in that form
from the map. Each check has a tampered reply that must FAIL; each kind of UNRUN reply must leave the run INCOMPLETE.
The tests also hold the restore order, the argv form and the report's fields.

This check does not demonstrate VTS itself or Google's VHAL test suite, anything of the reference VHAL beyond these
rows, anything on the emulator or the board (no test runs adb, and the replies to a set are the fake's own), that the
sampled values cover every value a row can hold, or any timing.

## The board form

The bridge also drives AAOS built from source and booted natively on a Raspberry Pi 5 (AOSP 17). That form stands
beside the emulator form, never in place of it: `--form emulator` stays the default, and its command text is unchanged.

- **Per-form values.** The VHAL's debug service, the debug command's verbs and flags, the reply strings a command is
  judged by, each row's property id and whether the board supports each row are the form's own. The emulator form's are
  the map's above. In `vhal_form.BOARD` every board value is read on the board over adb, each with a comment naming the
  read it came from. They equal the emulator form's, so the tests that catch a fallback to an emulator value run on a
  made-up table whose every value differs. A value unset (None or `UNVERIFIED`) refuses the board form, naming it, and
  the code never falls back to the emulator's. The board's values must also be in a fixed character set, since the
  service, verbs and flags reach the shell.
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
rule, the CARLA check included, is the operator's. No AAOS image material is included.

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

    python3 sdv/aaos/vhal_sink.py --from-witness FILE [--form F] [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]

- It replays a finished run's witness log (`vss-witness.jsonl`) with neither Docker nor the databroker, so the VHAL values can be replayed.
- The value records of the map's sources are offered in file order, each when the replay's clock has run its `t` less
  the first record's `t`. Other records, lines that are not JSON objects, other paths and malformed records are skipped
  and counted.
- The witness logs the CAN-fed paths only, so R6 has no source in this mode: each row whose source the file lacks is
  named at the start and never written.
- A file that cannot be read, or holds no value of a source, is refused before any adb call. After the last record one
  more tick writes the last values, and the VHAL holds them.
- It makes no check of what runs beside it: in the file mode the rule of where the bridge runs, the CARLA check
  included, is the operator's.

## The launcher

    python3 sdv/aaos/vhal_launch.py --beside demo|lab [--form F] [--serial S] [--adb PATH] [--meta FILE] [--instance K]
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
  read that fails or lists nothing (the CARLA check); a process of an exit test (`stack.py exit-test`), a step-3 run
  (`step3.py`), a record run's tooling (an argument `--record`) or a QEMU guest (`qemu-system-*`: a latency run, or a
  step-3 guest run); a container already named `sdv-aaos-tap`; a databroker outside the host's namespace (the dumpfile
  feed); no recorder image.
- **The checks are made once, at the start.** A replay meant to become a record looks like a demo replay to them, so
  `--beside` is the operator's word for what the bridge runs beside.
- **The end.** SIGTERM, SIGINT and SIGHUP are passed on to the sink and the tap as SIGTERM; a signal before the tap
  starts means it never does. The launcher waits for the sink, then stops the tap; a tap container still there is
  stopped and removed by its ID, found by its own label, never by the name. Its exit status is the sink's, or 1 when
  the sink ended with 0 but the tap had ended by itself with another status.

### The Orin form

    python3 sdv/aaos/vhal_orin.py --beside demo|lab --serial HOST:PORT [--meta FILE] [--instance K] [--per-tick-shell]
    (or --serial-file F in place of --serial: the login's own file, 0600, with that address as its one line)

`vhal_orin.py` runs the same sink and tap on the Orin's L4T, beside the Orin's own stack, and writes the Pi 5's VHAL in
the board form over the boards' switch. The sink and the tap are unchanged; only where they run and how adb is reached
differ. adb is never installed on L4T: it comes from a pinned arm64 tool image.

- **The adb server.** One container named `sdv-aaos-adb`, from the adb tool image by its pinned ID (`--pull never`),
  in the host's network namespace, the server on loopback only (`-L tcp:localhost:5037`, the nodaemon form; that argv is
  held by a test, and the image's adb has taken it on the Orin). The stack's flags, a read-only root, a non-root user,
  adb's home on a tmpfs (a fresh key each session, nothing kept), and the label `sdv.aaos.adb` with the launch's random
  word. A server of that name already running from the pinned image (another reader of the Pi 5) is reused and left
  running at the end; the launcher stops only a server it started, found by its label, never by the name. The server
  runs without `--rm`: when it does not come up, the last lines of `docker logs --tail 20` are printed before it is
  stopped and removed, so a line adb refuses leaves its message (not checked: the pinned image's adb refused no line).
  Also not checked: whether the image's adb server also opens an mDNS socket beside tcp 5037.
- **The labels**, as another reader (ota-lite) may read them. `sdv.aaos.tap=WORD` on the tap's container: a sink of this
  launcher has passed its start checks and is being fed. `sdv.aaos.adb=WORD`: an adb server some launch started, which
  may outlive its sink (a launcher killed hard leaves it running, and a later launch reuses it); it is absent when this
  launch reused a server. Neither label shows a sink between its start and its ready byte when the server was reused, so
  a reader that needs the sink idle must also look for a `vhal_sink.py` process.
- **The tap** runs in the recorder's arm64 pin (`images.json` `local.kuksa-csv-provider-recorder.arm64.id`), with the
  PC launcher's line, on the stack's databroker on the Orin.
- **The sink** runs as a host process on the Orin's `python3`, `--form board`, with `--adb` naming `orin-adb`, a
  wrapper that runs `docker exec -i sdv-aaos-adb adb "$@"`: the arguments are passed on as they are, through no shell.
  With `--serial-file` the sink gives adb the serial in `ANDROID_SERIAL`, which the wrapper, when it is set, passes into
  the container by name (`-e ANDROID_SERIAL`), so only `adb connect` and the route check hold the address on a command line.
  The sink starts after the server is up (its container running, a listener on 127.0.0.1:5037), and the tap only after
  the sink's ready byte, as on the PC. Not checked: when the sink kills an adb call it has timed out, it kills the
  `docker exec` client; the adb client that one started keeps running inside `sdv-aaos-adb`, which goes with a server
  this launch started but adds up in a reused one.
- **What it refuses**, each before anything starts: the board form with a value unset; a serial that is not an IPv4
  HOST:PORT; anything but Linux on aarch64; a `--beside` other than `demo` or `lab`; root; no `docker` or `ip` on the
  path; a wrapper that is not executable; an `SDV_CONTAINER_CPUSET` the stack refuses; the adb image's ID or config
  digest unset or malformed in `adb_image.json`; a process of a run the rule names (as on the PC); a container already
  named `sdv-aaos-tap`; a databroker outside the host's namespace; the recorder's arm64 pin or the adb image not
  present by its ID as linux/arm64; an `sdv-aaos-adb` container that is not running or not from the pinned image, or,
  with none, another listener on port 5037; and a route the Pi 5's root adb must not take. The CARLA check does not
  apply on the Orin and is not made there.
- **The route.** `ip -j route get` for the serial's address must answer one unicast route, on-link (not through a
  gateway, no via), through an interface that `/sys/class/net` knows, that is not wireless and that stands on no
  wireless interface (its `lower_*` and `brif/*` entries followed down): the Pi 5's root adb goes over the boards'
  switch, never over the Wi-Fi. The check reads the kernel's one answer, once, at the start. A docker query that
  fails or times out during the checks refuses too.
- **Loopback only.** A listener on port 5037 beyond loopback, at the start or while the server comes up, starts no
  sink; a server this launch started is stopped.
- **`SDV_CONTAINER_CPUSET`**, when set, is checked by the stack's own rule and put on both containers right after the
  stack's flags, as the stack puts it.
- **The end.** Signals are passed on as on the PC, and the tap's container is removed by its label; then the server is
  stopped and removed, only if this launch started it. The Pi 5's adb network port is the runbook's to close.
- **The adb tool image.** `adb.Dockerfile` is rendered from `adb_image.json` and the stack's base by its arm64 digest
  (read only): Debian's `adb` from a pinned snapshot and version, a non-root user. `adb_image.py check` holds the
  recipe to the rendering. `adb_image.py save --out DIR` (the PC) writes `sdv-aaos-adb-arm64.tar`, `docker save` of
  the pinned ID checked as the stack's bundle checks its image tars, with its sha256; it goes to the Orin beside the
  deploy set, and after the load `adb_image.py verify --loaded` checks the ID present as linux/arm64 with the pin's
  config digest. The image's ID and config digest are pinned from the image built on the PC; a value unset refuses every
  command that needs it, naming the field.

[tests/test_sdv_aaos_orin.py](../../tests/test_sdv_aaos_orin.py) holds it on a stub docker and a stub `ip`, a fake
`/proc` and `/sys/class/net` and fake processes: the server's line to the word, each refusal before anything starts,
the route check on `ip` answers, the order and the end, signals, the cpuset, the wrapper under `sh` with a stub
`docker`, and `adb_image.py` on a small image tar written in the test. It runs nothing on the Orin. The Orin form has
run there, functionally: from the Orin, beside a demo replay, it wrote the Pi 5's VHAL.

## The CLI

    vhal_tap.py's lines | python3 sdv/aaos/vhal_sink.py [--form F] [--serial S] [--adb PATH] [--meta FILE] [--per-tick-shell]

`vhal_sink.py` uses the standard library only, in WSL's own `python3`. It drives `vhal_core.Sink` on the real adb.

- **The live mode** reads the tap's lines on stdin, after the sink's start checks have passed. A value is offered; a
  `stream-ended` or `subscription-error` line is the source lost; the end of stdin writes what is pending,
  reports the source lost and ends the run. Other lines are skipped and counted. A terminal on stdin is refused.
- **The real adb.** `adb -s SERIAL` (adb.exe through WSL interop; `--adb`, else `SDV_AAOS_ADB`, else `adb.exe` on the
  path; the serial `emulator-5554` by default): `get-state`; `root`, then `wait-for-device` and `shell id -u`, which
  must answer 0; `getprop sys.boot_completed`; `dumpsys -l`. The persistent shell is `adb -s SERIAL shell` with pipes,
  its output cut at each LF by a reader thread. `--per-tick-shell` takes the fallback instead: one
  `adb -s SERIAL shell "<line>"` per tick.
- **The end.** SIGINT, SIGTERM or SIGHUP closes the shell, and the counters are printed on stdout: run output,
  never a figure of a result. A signal during the start refuses it. Exit 0 at the end of a run, 1 on a refusal, 2 on a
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

## The units service (Pi 5)

`device/` holds a script for the Pi 5's vendor image, apart from the bridge: the reference VHAL loads its defaults at
each start and stores nothing, so a display unit chosen in the Settings UI resets on every boot.
[car_units_persist.sh](device/car_units_persist.sh) waits for `sys.boot_completed=1` and for `car_service` to answer a
get, restores the saved values from `/data/vendor/car_units/units.txt` with `cmd car_service set-property-value`, sets
`vendor.sdv.units_restored=1`, then polls on a fixed period (`POLL_S` in the script) and saves on change. It keeps the
seven display-unit properties and HVAC_TEMPERATURE_SET in areas 0x1 and 0x4. The state file has one `key value` per
line, written to a temp file and renamed. The restore skips and logs any line whose key is not in the list or whose
value is not one of the property's allowed values (the AVD's configArrays; a temperature off the Pi 5's 17.5 to 32.5 grid in
0.5 steps is skipped, never rounded). Saving starts only after the restore has finished, and the marker is set only
then and never cleared. The log tag is `car_units_persist`. It runs as root under permissive SELinux. The temperature range
is the Pi 5's; the Android 15 emulator's is 16.0 to 28.0, so its temperatures from 16.0 to 17.0 (17.0 is its boot value)
are off the table and are not reported or saved until set to 17.5 or more.

Each restored value is read back. A key that does not read it, because `car_service` refused the set or applied it
late, is logged as `restore of KEY failed` and held: its saved line stays in the file while it reads the boot default,
and it is released when it reads the saved value or any other value. The marker still ends the pass when a set failed,
so it means the restore pass ended, not that every value took. A user who picks the boot default for a held key is
not told apart from the default, so that choice is not saved. The marker holds per boot: a second start of the script
in the same boot restores again with the marker already set.

On the board image, the OTA launcher is the only launcher and runs the script's vendor copy, so
[init.car_units_persist.rc](device/init.car_units_persist.rc) is not installed there. The `.rc` is the form the AVD
rehearsal installs (`-writable-system`) and the source of record if that choice changes; it is never installed beside
the launcher. Its `seclabel u:r:shell:s0` relies on permissive SELinux, but the AVD was read with SELinux enforcing,
from the su domain: the rehearsal needs the AVD started permissive (or the seclabel changed for it), and whether the
shell domain may set the marker or write `/data/vendor/car_units` under enforcing was not read. The bridge is unchanged.

[tests/test_sdv_aaos_units_persist.py](../../tests/test_sdv_aaos_units_persist.py) runs the script under `sh` in WSL with
stub `cmd`, `getprop`, `setprop`, `log`, `mv` and `sleep` and a temp directory standing for `/data/vendor/car_units`:
the parse of each get shape the AVD printed, the validation of every bad line, the restore before any save, a set
that is refused or late, and the marker after the restore. The script tests are skipped on Windows. It does not show
the script on the AVD or the board, Android's own shell, the set forms car_service accepts (the boolean's, the
decimal unit code's, the temperature's) or a production VHAL's storage. It shows nothing with SELinux enforcing,
nothing about a power cut right after a change (the save is periodic), and no timing. An app that reads in the first
seconds of a boot can still see the default.

## The cockpit app

[cockpit-app/](cockpit-app/) is an Android app for the AAOS cockpit, rehearsed on the emulator; its main screen has run
on the Pi 5. That screen shows the speed (R2, in the unit `VEHICLE_SPEED_DISPLAY_UNITS` reads), the gear (R4 and R5,
one label per `VehicleGear` code, `GEAR_PARK` included), the hazard telltale (lit when R6 reads `ON`, and only then),
the seven display units and the row-1 `HVAC_TEMPERATURE_SET` set points of the cockpit table (held in Celsius, shown in
the unit `HVAC_TEMPERATURE_DISPLAY_UNITS` reads). A value whose property is unavailable or was never received shows NO
DATA, never a default; a value the table does not allow shows NOT IN TABLE. While the speed or temperature unit is
unknown, the value is shown in the unit the VHAL holds it in (m/s, Celsius). The settings are marked not yet restored
unless `vendor.sdv.units_restored` reads `1`; the app does not read that property yet, so it always marks them so. The
main screen's one input is a button that opens the settings screen.

The settings screen writes only the cockpit table's settable entries: the six settable display units and the row-1
set points. `VEHICLE_SPEED_DISPLAY_UNITS` stays report only, as do the row-2 set points: neither has a row there, and
the write model refuses both. Each row shows the value read back and offers a button per allowed value, or lower and
raise for a set point, which step the value read back by one step of its area's grid. The grid is the vehicle's: the
app reads it from `HVAC_TEMPERATURE_SET`'s config once per CarService connection (the configArray's first three
numbers, in tenths of a degree Celsius, of the form the conformance check's C6 asks for, and each area's min and max,
which must be the grid's ends where the config gives them) and holds no grid of its own. The config's calls
(`getAreaIdConfigs`, each area's `getMinValue` and `getMaxValue`) are held only by compiling them against the SDK's
`android.car.jar`: that the limits arrive as `Float`, what CarService hands back for an area with no limits, and which
areas the config lists are from memory of the platform and not read on an image, and a config the VHAL changes later is
not followed. With no grid of that form a set point that was read shows NOT IN TABLE (NO DATA while it is not read) and
a tap on it is refused; the app never falls back to `TEMP_GRID`. A tap asks
[WriteModel.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/WriteModel.kt), which imports nothing from Android, for the
write: the property, area and value, or a refusal for a key the table does not hold or marks report only, a value of
another kind than the entry's, a code the entry does not allow, or a set point that is not finite or off the grid,
which is never rounded onto it. The bridge's rows R1-R6 and every property in `NOT_WRITTEN` are refused even where a
table marked them settable. [CarWriter.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/CarWriter.kt) is the app's one
write: it sets only what the model returned, through `CarPropertyManager`, off the main thread. A write is made only on
a tap, never when a screen opens or resumes, and each screen shows the value read back, never the one asked for. On
the Pi 5 the cockpit agent is to see such a write as a local change and report it. The settings screen is not exported
and not marked distraction optimised, so CarService is expected to keep it closed while the car moves (read on the
emulator only).

The main screen also shows the Orin's last status: the OTA status file's `image_id`, `scenario` and `result`
(sdv/ota/ota_lite.py) and the cockpit agent's `cockpit_link` (labelled last received), each as sent but the image id,
shown as `sha256:` and its first twelve hex digits, then `...`, so that its row fits on one line; `(none)` for the
status file's null, which is no value of either token form; NO DATA for a part not sent; and the status's age in
sessions, a session being one boot of the device (Android's boot count): received in this session, in an earlier
session, in a session not known, or no status received. The age is a label, never a count or a time, and the screen
shows no other figure of the status. [app_status.py](app_status.py) sends it from the Orin:

    python3 sdv/aaos/app_status.py --serial SERIAL [--adb ADB] [--status FILE] [--report FILE]

It reads the status file (ota_lite's path by default) and the agent's report file, and sends one `am broadcast` with the
action `sdv.cockpit.action.STATUS` to the explicit component `sdv.cockpit/.StatusReceiver`: `--es KEY VALUE` for each
allowlisted key, `--esn KEY` for a null, `--include-stopped-packages`, and nothing else; the report's cockpit keys are
never sent. A file that is missing is no part; a status file of any other form than ota_lite's (an extra, missing or
duplicate key, a value off its rule, over its size, not JSON), a report that is not one JSON object of its size with a
`cockpit_link` of `up` or `down` (its other keys are not judged, as they are never sent), or a path that names no
regular file (a FIFO is refused without waiting on it, a directory too) refuses the whole send, and nothing is sent.
`--status` takes the file ota_lite's `write_status` writes, `status.json`, never ota_lite's release record,
`release.json`, which is refused as not of its form; the OTA part goes whole, its three keys each once, or not at all.
The argv is built word by word and given to adb as a list, never through a shell on the Orin; adb's `shell` hands the
words to the device's shell, so each one is held to letters, digits and `._:/-`, and every value is a fixed word or one
of ota_lite's token forms. On the Orin `--adb` names `orin-adb`, so the call goes through the Orin form's adb server,
whose launcher checked the route to the Pi 5; the sender opens no connection, runs neither `adb connect` nor `adb root`,
and adds no route or listener. It exits 0 only when `am` printed the app's taken code: the receiver sets the broadcast's
result code to its taken code once it has kept the status and to its refused code on every other way out, and `am`
prints the final code on its completion line. It exits 1 when adb failed, when the app refused the status, or when no
receiver set a code (the app not installed or not reached); 2 when it refused before adb ran.
[StatusReceiver.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/StatusReceiver.kt) is declared once in the manifest, not
exported and with no intent filter, so only the app's own uid, the system or root (the Orin's root adb) reaches it. It
takes a broadcast only with that action, reads only the four allowlisted keys, each a string or a null, and never reads
another key; [StatusModel.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/StatusModel.kt), which imports nothing from
Android, accepts the status only when each value keeps its rule, and the receiver keeps it in the app's own preferences,
replacing the last one whole, with the session it arrived in, and answers the taken code only once its preferences file
is written (a synchronous write: when it fails the code stays refused, though the screen may show that status until the
app's process ends, from memory of the platform, not checked). A status the model refuses leaves the last one shown. The
stored status is judged again when it is read.

[CarReader.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/CarReader.kt) subscribes through CarService's
`CarPropertyManager` and never writes a property. The manifest asks for eleven car permissions: the five these reads
need, the two more the writes need (`CONTROL_CAR_DISPLAY_UNITS` and `CAR_VENDOR_EXTENSION` for every display unit
but the temperature's, from memory of the platform's property table; the temperature's unit and the set points take
`CONTROL_CAR_CLIMATE`), and four held for later versions (`CAR_MILEAGE`, `CAR_TIRES`, `CONTROL_CAR_DOORS`,
`CAR_DRIVING_STATE`; a privileged permission reaches an update only if the version in the image asked for it, and the
app uses none of the four yet). It asks for no network permission; it requires no hardware feature, and its launcher activity is
marked distraction optimised. `CAR_EXTERIOR_LIGHTS` for R6, `CONTROL_CAR_CLIMATE` and `CAR_VENDOR_EXTENSION` are not
in the SDK's `android.car.jar` and are expected to be system permissions (not read on the Pi 5's image), as is
`CONTROL_CAR_DISPLAY_UNITS`, so on the emulator the app is installed as a privileged app with
[device/privapp-permissions-sdv.cockpit.xml](cockpit-app/device/privapp-permissions-sdv.cockpit.xml); on the Pi 5 it
is to be signed with the image's platform key. No key, keystore or signing configuration is in the tree: the debug build
is signed with the Android Gradle plugin's own debug key, which stays in the user's home directory.
[CockpitModel.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/CockpitModel.kt) turns the values into text and imports
nothing from Android. [VhalIds.kt](cockpit-app/app/src/main/kotlin/sdv/cockpit/VhalIds.kt) copies the ids and codes of
[vhal_map.py](vhal_map.py) and [cockpit_table.py](cockpit_table.py). The SDK's `android.car.jar` gives
`VEHICLE_SPEED_DISPLAY_UNITS` as `0x11400604` and names nothing `0x11400605`; the app reads it by the SDK's
`0x11400604`, which CarService is expected to serve from the VHAL's `0x11400605`, the id `cmd car_service` and the
cockpit table use and the emulator image lists; `0x11400605` is refused by `CarPropertyManager`. The app's
entry keeps the table's key, `0x11400605`.

The build is Gradle with a wrapper pinned by its distribution's checksum and Gradle's dependency verification
metadata: the Android Gradle plugin 8.13.2, the Kotlin plugin 2.4.21, minSdk, targetSdk and compileSdk 35, the
platform's optional `android.car` library, no AndroidX and no other runtime library than Kotlin's standard library.
It needs a JDK, the Android SDK's `platforms;android-35` and `build-tools;35.0.0`, `JAVA_HOME` and `ANDROID_HOME`:

    cd sdv/aaos/cockpit-app
    gradlew --offline assembleDebug testDebugUnitTest

`--offline` needs a Gradle home that already holds every verified artifact; without it, the first build fetches them
from Google's Maven repository and Maven Central and checks each against `gradle/verification-metadata.xml`.

[tests/test_sdv_aaos_app.py](../../tests/test_sdv_aaos_app.py) runs everywhere, CI included, without a JDK: it reads the
Kotlin constants and the manifest as text and holds every row, enum code, cockpit entry (the speed units' id through the
test's `MANAGER_ID`), and never-written id to the two Python modules; that no Kotlin source names `TEMP_GRID` or holds
the ends of AOSP's two reference grids as a literal, that only the model and CarReader's one line from
`HVAC_TEMPERATURE_SET`'s config build a grid and no other source holds a list of three or six numbers, that CarReader
takes the grid before the subscription and empties it on each new connection, on stop and when CarService is lost, and
that the settings screen takes the reader's; the permission lists (no network permission among them), the required
features, the distraction optimised flag on the launcher (no alias), its absence on the settings screen, the one
receiver, and the priv-app allowlist; that the app's settable set, the settings screen's rows and the JVM test's list
equal the table's settable entries; that no source file but the writer names a set call of the Car API, that the writer
sets only what the model made, off the main thread, that the settings screen writes only from a button's tap, and that
no file names a shell command that sets a property; which rows CarReader reads under which permission, and that it does
not wait for CarService on the main thread; that the screen lights the telltale by the model's rule; the four build
files whole and the wrapper files by their SHA-256; and the tree (exactly the package's files, no keystore or key, ASCII
text). The JVM tests under [cockpit-app/app/src/test/](cockpit-app/app/src/test/) run with the build, on the PC only:
each gear code's label, the speed and temperature in each display unit, the telltale and when it is lit, NO DATA for
every unavailable or missing property, the restored marking, the screen's fields (no timestamp, rate or count among
them), the copies against the SDK's constants, and the write model: each allowed value of each settable entry planned as
itself, every grid point of both row-1 areas on AOSP's two reference configs (impl/3's and impl/current's), and refusals
of the speed units, the row-2 set points, R1-R6 and `NOT_WRITTEN`, codes off the allowlist, values of another kind, set
points off the grid or not finite, set points of an area with no grid (NO_RANGE), and steps past the grid's ends or from
no value; the grid's rule case for case with the conformance check's (the configArray's form, an area's limits, a value
on the grid as binary32, a step of 0.3), and the buttons stepping the Celsius grid while the display shows Fahrenheit;
and the status model: every key off the allowlist dropped unshown, each value off its rule refused, the OTA part only
whole, `(none)` (no value of either token form) and NO DATA, the image id shortened, each age, and a stored status
judged again on load. [tests/test_sdv_aaos_app_status.py](../../tests/test_sdv_aaos_app_status.py) runs everywhere: the
sender's rules against ota_lite's text and the agent's constants; the status file and the report read, and each form off
its writer's refused; the argv word for word, a null as `--esn`, every word for the device's shell in its set, a key off
the allowlist, a value off its rule, an OTA part that is not whole or a serial of no adb form refused before adb runs,
the status file ota_lite writes sent and its release record refused, and nothing sent when a file is refused or nothing
is there; a FIFO at a file's path refused without blocking (where the system has FIFOs), and a directory at either path
refused; the agent's full report read under the report's size cap; the exit codes on a fake runner, exit 0 only on the
app's taken code, the runner given the sender's adb timeout, the real runner given a list and no shell, and no shell
route in the source; and, as text and never run (no JVM test reaches the Android half), the receiver's declaration, the
Kotlin channel and result codes equal to the sender's, the receiver's action check and its reads by the allowlisted keys
only, as exact lines: the taken code set only after a save that was written, the save of only what the model accepted,
the store's whole replace with its session in one synchronous edit, each value in its own row, the screen following the
store while it is up, and one label per age.

This section does not demonstrate more than functional runs: on the Pi 5 the main screen has shown the speed and the
gear, and the settings screen's writes were read back on the emulator only. No write has been made on the emulator or
the Pi 5 that the car refused, so the screen's line for one ("Not written") has not been seen. It does not show that one
APK runs unchanged on the Pi 5's AOSP 17, that the eleven permission names exist on either image, which are granted, or
that `CONTROL_CAR_DISPLAY_UNITS` with `CAR_VENDOR_EXTENSION` is what a display unit's write needs; that CarService on
the Pi 5 keeps the settings screen closed while the car moves or under the no-setup restriction (read on the emulator
only; the app reads neither the driving state nor the UX restrictions), or that it judges the main screen distraction
optimised (only the manifest's flags are checked). It does not show that CarService's `CarPropertyManager` serves
`0x11400604` to an app from the VHAL's `0x11400605` on the Pi 5's AOSP 17 (read on the emulator only): if
it does not, the speed unit shows NO DATA and the speed stays in m/s. It does not show that the cockpit agent reports
the app's write, nor anything of the cloud's path for the settings. The app does not read the restored marker. The
status channel has reached the app on the emulator only. So it is not shown on the Pi 5 that `am` delivers an explicit
broadcast from root adb to a receiver that is not exported, that `--include-stopped-packages` and `--esn` are taken as
written, that `am` prints the receiver's result code (it is expected to send the broadcast ordered; if it does not, no
send exits 0), that the boot count is readable, or that the screen shows a status; nor which Android user's receiver
takes the broadcast on a build with a headless system user (the sender names no user, and the app's preferences are kept
per user), nor that the main screen's left column, with the status's six rows added, fits the Pi 5's 1024x768 display
without scrolling; nor a status delivered while the Pi 5 is offline (nothing queues it). The link state shown is the
last one that arrived: when the adb link itself is down, `down` cannot arrive and the screen keeps `up`, and the sender
does not check that the report file is fresh, so an agent that has stopped leaves its last value. A send that timed out
exits 1, but only the `docker exec` client is killed: the adb client it started inside `sdv-aaos-adb` may go on, so the
status may still arrive, and such clients add up in a reused server (not checked, as for the sink). It does not show
that a setting written before the units service's restore ends is kept: the settings screen takes a tap at any time, and
on the Pi 5 that restore then sets the saved value over it. Nothing here times the app, a frame, a property event or a
write, and nothing claims conformance to the Android Compatibility Definition Document or any test suite.

## The cockpit agent (Orin)

[cockpit_agent.py](cockpit_agent.py) runs on the Orin: it reads the Pi 5's cockpit settings over adb and writes a report
file for the connector to publish, and, behind a switch that is off by default, decides the values the cloud wants by
rule 2 and may write an accepted one to the Pi 5. [cockpit_table.py](cockpit_table.py) holds what it reads: the seven
display-unit properties and HVAC_TEMPERATURE_SET in five areas, each with the codes it may hold (the AVD's
configArrays, by number; the temperature on the Pi 5's 17.5 to 32.5 grid in 0.5 steps, never rounded) and its direction
(speed display units and the rear-row temperatures report only). Its keys and codes equal the units service script's,
the rear areas aside (read here only).

**How it starts.** On the Orin `sdv-cockpit-orin` (`sdv/cpp/cockpitorin`, C++, in the deploy set's `bin/`) starts it, run
by the login, never as root:

    <deploy>/bin/sdv-cockpit-orin server start --serial-file F | server stop | server status
    <deploy>/bin/sdv-cockpit-orin agent start --serial-file F --state-dir D [--downlink off|dry|apply] --cpus LIST
    <deploy>/bin/sdv-cockpit-orin agent stop | agent status

`server start` starts the day's one `sdv-aaos-adb`, the Orin form's server line and checks, for every reader of the Pi 5
to reuse; one already running from the pinned image is left alone. It notes its label's word in
`/run/sdv-local/cockpit/adb-server.word`, and `server stop` stops that server only, by its ID. Set
`SDV_CONTAINER_CPUSET` before `server start` (the stack's CPU rule): unset, the server runs on no CPU list of its own. A
reboot empties `/run`, the word with it, and leaves the container `exited`: both commands then leave it alone, so read
its `sdv.aaos.adb` label and remove it by hand (`docker rm sdv-aaos-adb`) before the next `server start`. `agent start`
refuses before anything starts (root, a host that is not Linux on aarch64, no pinned server, the route, a listener on
port 5037 beyond loopback, an active unit, a fault of the serial file, a state directory missing, under `/run`, `/tmp`
or `/var/lib`, or in the deploy tree, a CPU list the stack's own rule refuses), makes the report and desired directories
under `/run/sdv-local/cockpit`, and starts this script as the transient unit `sdv-cockpit-agent`, as the login, with
`NoNewPrivileges` and the CPUs of `--cpus`. It then reads the unit `active` over a settle (`SETTLE_NS`), since the
script's own start checks come after systemd has started it; a unit that ends in that time is exit 1, and its journal
says why. After it, `agent status` and the journal's `cockpit_link` lines say how the agent does. `agent stop` stops the
unit and reads it back `inactive`. Keep the state directory on disk, the same every day. `--serial-file F`, for this
script in place of `--serial`, is the login's own file (no link, no other user's access) with the Pi 5's `HOST:PORT` on
its one line, read once; with it no logged line and no command line but `adb connect`'s and the launcher's route check
holds the address. The stack gives the connector the two directories (`SDV_COCKPIT_REPORT_DIR`,
`SDV_COCKPIT_DESIRED_DIR`, `sdv/stack`).

Every `POLL_S` it sends one line through a persistent `adb shell` (the board form's syntax, a network serial only): the
Pi 5's boot id, one `getprop vendor.sdv.units_restored` and one VHAL debug `--get` per property id, the area picked by
each reply line's `areaId:`. Nothing is taken as a local change until that marker reads `1`, the units service's sign
that its restore pass ended in this boot; a new boot id waits for it again. A value that differs from the ledger's last
reported value is a local change and gets that key's next local sequence number; a value outside the table's set is
logged and not taken. The ledger and the report are written to a temp file and renamed, the report first and only on a
change. The report holds each reported value and `cockpit_link`, `down` while adb, the Pi 5 or the shell is gone or no
`--get` gives a value line, with the ledger left as it was. It is whole state: its reader publishes only the keys whose
value differs from its own last publish. When the agent stops cleanly it writes `cockpit_link` `down`; a refused start
or a crash leaves the file as it was. A ledger that is not of its form, or cannot be read, refuses the start, so the
sequence numbers never restart.

**The switch**, `--downlink off|dry|apply`, defaults to `off`: the read side alone, byte for byte as before the switch,
with no desired file opened, no `set-property-value` sent and no new file written. Any other value refuses the start.
`dry` and `apply` read the connector's `desired.json` from `--desired-dir` once a poll, after the poll's local changes
are taken and reported, and only in a poll whose gate is open and whose link is up. A write needs both switches on: the
connector's `SDV_TWIN_COCKPIT_DOWNLINK` and the agent's `apply`. The connector writes the file's version 2, with the
reported value a pending change is confirmed by; a version 1 file (from an older connector image) holds every
key under `apply`.

**Rule 2** ([cockpit_rule.py](cockpit_rule.py), pure functions) decides each settable key once per desired stamp, the
service's own clock, never the Pi 5's or the Orin's. A file that is not of its form holds every key, logged by its
reason. A value not of the key's kind is `not_allowed`, one outside its set `out_of_range`; one older than seven days by
the stamps `expired`. A key with no reported stamp yet waits. A local change not yet confirmed in the shadow, a reported
value in the file that is not the car's, or a car report stamped no earlier than the cloud's write, is
`superseded_local`: the car wins a tie. The local changes come from the ledger's sequence numbers, which `downlink.json`
records as accounted for, so a change taken with the switch off, before a failed write or before a crash is still found;
with no `downlink.json` beside a ledger every key the ledger holds counts as changed. A change taken in an earlier poll,
or at a first run (no ledger at the start), may be in the shadow already, so its pending mark holds no stamp and a
version 2 file that shows the car's value confirms it; keep the state directory, as a lost one is a first run. A version
1 file confirms none. While the connector knows a key's reported value in the shadow is behind the car, it writes that
key's reported value and stamp null, and the key waits. A scenario on the Orin (a container labelled `sdv.aaos.tap`, a
`vhal_sink.py` process, or a run the launcher's rule names; a failed query counts) is `busy_scenario`. A value the car
already holds is `same`. Otherwise `dry` records `would_apply` and sends nothing, and `apply` writes its intent to
`downlink.json` before it sends `cmd car_service set-property-value` (the property in hex, the area in decimal, the
value as the units service script writes it), then reads the key back: its value is `applied` and the ledger takes it as
a change the agent made, a third value is a local change that supersedes, and the old value after two more polls is
`apply_failed`. One write a poll, none while another is unconfirmed; an intent found at a start is decided by the next
read and never sent again. Each decision goes to `outcome.json` beside the report, a stamp and an outcome, no value; no
log line holds a desired or reported value.

[tests/test_sdv_cockpit.py](../../tests/test_sdv_cockpit.py) runs it on a fake adb shell and a temp directory: the
AVD's temperature `--get` reply verbatim and int and boolean replies built in its shape, the gate, an Orin restart
on the same ledger, a lost link, the writes, and the switch off against the read side's own transcript.
[tests/test_sdv_cockpit_rule.py](../../tests/test_sdv_cockpit_rule.py) holds each row of the rule, the parser's
refusals, and `dry` and `apply` on the same fakes with a set the fake shell answers and a fake `docker ps`. The
connector reads `outcome.json` and clears each decided write in the cloud with its reason (`sdv/connector`);
[tests/test_sdv_cockpit_link.py](../../tests/test_sdv_cockpit_link.py) runs this agent on the same fakes beside the
connector on its fake shadow.
[tests/test_sdv_cockpit_orin.py](../../tests/test_sdv_cockpit_orin.py) runs the launcher on stub tools and fake `/proc`
and `/sys` files. It does not show the clear on the account, any apply on the board or the AVD, that the set works on the
board or how soon it reads back, two adb readers of one Pi 5, the launcher, its unit or the serial file on the board,
the unit properties' `--get` replies (not read on the board or the AVD), the unit names the AVD did not print, or any
figure.

## What this does not demonstrate

- **Anything on the emulator.** No test runs adb or starts the emulator or a container; the numeric `--set`, a negative
  value after `-f`, the persistent shell through WSL interop, each row's support on the image and whether the
  emulator's Car data panel shows the writes remain unverified.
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
- **Any partition between AAOS and QNX, any GPU partitioning, or any safety property.** Everything runs on the PC, or on
  the PC and the Pi 5 in the board form, or on the Orin and the Pi 5 in the Orin form. No QNX monitor is in the path,
  and the UX restrictions are a UX policy, not a safety mechanism. In the Orin form there is no isolation between the
  sink, adb and the ADAS stack on the Orin. Root adb from the Orin to a permissive `userdebug` Pi 5 is a trust statement
  for the demo, not a security design.
- **That the map is complete**: it holds the six rows above, for the stack's own signals.
