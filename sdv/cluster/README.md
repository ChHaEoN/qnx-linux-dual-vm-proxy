# sdv/cluster: the instrument cluster's portable code

An instrument cluster for QNX on a Raspberry Pi, fed with simulated vehicle values from the SDV stack on the Orin
through a one-way UDP feed. The feed contract is written in Python and C, with the display units the cluster draws
in. The portable renderer uses `cl_render.c`, `cl_render.h`, the glyph table `cl_glyphs.h` and the sine table
`cl_sine.h`, written by `clsine.py`. The feeder, `feed.py`, has its own deploy set for the Orin. The feed step is
`cl_step.c` with `cl_step.h`, and the Linux back end is `cluster-sim` (`cluster_sim.c`). The QNX back end,
`qnx-cluster`, is built from `qnx_cluster.c` (the Screen calls) and its portable half `cl_app.c` with `cl_app.h`.
The `Makefile` builds both back ends. Tests run the portable parts on Linux with a display stand-in; they do not
show the QNX build or a board's display.

| file | what it is |
|---|---|
| `clfeed.py` | The feed in Python: `encode` (an honest datagram), `pack_bits` (each f32 slot's exact bits, for injection), `drop_reasons` and `decode` (the drop rules), `clamp_input` and the conversions (`speed_kmh10`, `ctl_kmh10`, `ax_cms2`, `steer_d10`), `state_from_feed` (the display-unit reference), and the vector writer (`vectors_text`; `python3 -B clfeed.py vectors OUT`, `check FILE`). Standard library only. |
| `cl_link.h`, `cl_link.c` | The cluster link: the QCS1 state record (72 bytes) the QNX guest publishes and the host draws, and its rules. `cl_link_encode` and `cl_link_decode` (the refusal rules, `CL_LINK_BAD_*`), `cl_link_shm_publish` (the shmem form's writer), and the host's side `cl_link_rx_init`, `cl_link_rx_udp`, `cl_link_rx_shm` and `cl_link_rx_tick`, whose `rx.state` is what is drawn. Held to `cllink.py` by tests/fixtures/cluster/qcs1-vectors.txt. Plain C99, integers only, with the compiler's `__atomic` builtins for the counter; no socket, shared-memory, clock or Screen call. |
| `cllink.py` | The link's reference in Python: `encode`, `refuse_reasons` and `decode`, `shm_publish`, `LinkRx` (the stale, order and sequence-lock rules), and the vector writer (`python3 -B cllink.py vectors OUT`, `check FILE`). Standard library only. |
| `day2-play.jsonl` | The play walk: a state file sent through `feed.py play` on the Orin, one JSON line per state (the helper that calls `play` and times the dumps is not in this tree). A lead-in that no dump is taken of and that draws no golden, then one state for each of seven goldens of `tests/fixtures/cluster/render/manifest-1920x1080.sha256` in turn (parked-n, moving-d, reversing-r, stale-steer, hazard-lit, set-speed, frozen), each right after a `# golden: <name>` line naming the golden its dump in the middle of its hold must equal. No time in a neighbouring hold draws a hold's golden, the next hold's first `CL_STALE_MS` included, so a dump that slips reads as a difference. hazard-dark is not in the walk (a dump is at the blink's lit phase); no-data is not either, though a `silent` line would reach it. Each hold is a design value, at least `MIN_HOLD_MS` (20000) of tests/test_sdv_cluster_play.py, which drives the file through `cl_feed_step` to each golden; every value is simulated. |
| `cl_feed.h`, `cl_feed.c` | The feed in C: `cl_feed_decode(buf, len, &feed)` returns `CL_FEED_OK` or the first drop rule broken (`CL_DROP_*`), and leaves `feed` as it was on a drop; `cl_state_from_feed(&feed, &vals)` writes the display state. Plain C99 with libm. |
| `cl_state.h` | `cl_state`, the display state the decoder, the feed step and the renderer share; its fields, with their names and types, are an interface. |
| `cl_render.h`, `cl_render.c` | The renderer: `cl_render(canvas, state, t_ms)` draws a `cl_state` into a `cl_canvas` the caller owns; the dump (`cl_render_dump`, `cl_dump_ppm`), the PPM writer `cl_ppm_write` and `cl_canvas_swap_rb`. Plain C99 with stdio and stdlib, integer arithmetic only. |
| `cl_guest.h`, `cl_guest.c` | `qnx-cluster-guest`'s portable half: `cl_guest_main(argc, argv, &platform)` takes the command line and runs the QNX guest's loop (the feed socket, `poll()`, the clock, the signals, `cl_feed_step` and `cl_tick`, and each period's publish of the state as a QCS1 record over the link, shmem or UDP), each pass of reads bounded by `cl_guest_drain`, behind a region the back end opens. POSIX only. |
| `qnx_cl_guest.c` | `qnx-cluster-guest`, the QNX guest's back end: the shared-memory factory of `qvm/guest_shm.h` and the region's mapping, and nothing else; its `main` hands `cl_guest_main` the region, every address at port 7190, the link's port 7192 and the frame period. Built only by qcc. |
| `guest.mk` | `make -f guest.mk qnx-cluster-guest` (qcc, once the SDP's environment is sourced) into `OUT`, a directory outside the tree; it includes the `Makefile` for its variables and its `OUT` rules. |
| `cl_glyphs.h` | The letters the cluster writes (P R N D, km/h, NO DATA, SIM), each 7 rows of 5 cells, drawn for this project cell by cell in the source. Included by `cl_render.c` only. |
| `cl_sine.h`, `clsine.py` | The renderer's quarter-wave sine table and the script that writes it: `python3 -B sdv/cluster/clsine.py write sdv/cluster/cl_sine.h`, and `check FILE` to compare. `cl_sine.h` is included by `cl_render.c` only. |
| `cl_step.h`, `cl_step.c` | The feed step: `cl_feed_step(&ctx, now_ms, buf, len)` takes one datagram and `cl_tick(&ctx, now_ms)` none, each on the caller's clock, and both write the `cl_state` in `ctx` (the order rule, each slot's freshness, NO DATA and the needle), with the drop counters beside it. Plain C99, integers only; no clock read. |
| `cluster_sim.c` | `cluster-sim`, the Linux back end: `--render-state FILE --dump PATH [--size WxH]` dumps one datagram's state as a PPM, and `--listen` takes UDP on loopback through `cl_feed_step`, with PPM frames and a dump, for a live check on the PC. POSIX only. |
| `cl_app.h`, `cl_app.c` | `qnx-cluster`'s portable half: `cl_app_main(argc, argv, &platform)` takes the command line and runs the one-shot dump, the test pattern (`cl_app_pattern`) or the cluster's live loop (the socket, `poll()`, the clock, the signals and the dump's write, each pass of reads bounded by `cl_app_drain`), behind a display the back end opens. With `--source link` the loop draws the guest's QCS1 record instead (`cl_link.c`'s rules; each pass of the udp form's reads bounded by `cl_app_link_drain`), from the region the back end attaches or from a socket. With `--source score` the feed comes over S-CORE, through the loader the back end hands over. POSIX only. |
| `qnx_cluster.c` | `qnx-cluster`, the QNX back end: the Screen calls of both routes (`--route window` and `--route pixmap`) and the attach of the link's vdev-shmem region `cl-qcs1` by `hyp_shm.h`'s calls, and nothing else; its `main` hands `cl_app_main` the display, every address at port 7190, the frame period, the region's attach and the link's port 7192. Built only by qcc. |
| `Makefile` | `make cluster-sim` (gcc) and `make qnx-cluster` (qcc, once the SDP's environment is sourced, with `cl_link.c` and `-lhyp`), each into `OUT`, a directory outside the tree. The guest's binary is `guest.mk`'s one target, `make -f guest.mk qnx-cluster-guest`, which includes this file for its variables and its `OUT` rules. `make cluster-pc` (gcc) is `qnx-cluster` on a PC, with pictures for a display. |

## The feed (v1)

One datagram per feeder tick, UDP over IPv4 to port 7190, exactly 48 bytes, little-endian, every f32 IEEE binary32.

| bytes | field |
|---|---|
| 0..3 | magic, ASCII `QCF1` |
| 4 | version, 1 |
| 5 | flags, each "a value is present": b0 v, b1 a_x, b2 steer, b3 gear, b4 hazard, b5 ctl_v; b6 and b7 zero |
| 6..7 | u16 age in ms of the oldest present periodic value (v, a_x, steer, gear, ctl_v), saturated at 0xFFFF; 0 when none is present; the hazard never enters it |
| 8..15 | u64 seq, from 1 at each feeder start |
| 16..23 | u64 the feeder's CLOCK_MONOTONIC in ns, for the order rule |
| 24..27 | f32 v, m/s, signed (`Vehicle.DualVm.Motion.LongitudinalVelocity`) |
| 28..31 | f32 a_x, m/s^2 (`Vehicle.Acceleration.Longitudinal`) |
| 32..35 | f32 steering angle, degrees, positive left (`Vehicle.Chassis.Axle.Row1.SteeringAngle`) |
| 36..39 | f32 ctl_v, m/s (`Vehicle.DualVm.ControlCommand.Velocity`) |
| 40 | i8 gear (`Vehicle.Powertrain.Transmission.CurrentGear`) |
| 41 | u8 hazard, 0 or 1 (`Vehicle.Body.Lights.Hazard.IsSignaling`) |
| 42..47 | zero |

- An absent slot is all zero bytes (0.0, never -0.0). The feeder passes each value as the databroker serves it; only
  the cluster converts units.
- **The drop rules**, checked in this order, each dropped and counted with no reply: a length other than 48; a wrong
  magic; a wrong version; b6 or b7 set; a non-zero byte in 42..47; a non-zero byte in an absent slot; a non-zero age
  with no periodic slot present; a present f32 that is not finite; a present hazard byte other than 0 or 1; seq 0.
  `CL_DROP_*` and `clfeed.DROP_CODES` number them alike, so a receiver can count drops by rule.
- **The receiver's backstop.** A datagram whose age exceeds `FEED_AGE_MAX_MS` (500) is accepted, but every periodic
  slot in it is taken as absent; the hazard is kept. While the feeder keeps its own bound, this never fires.
- **It never carries** anything the QNX monitor produces, any address or host name, or any system figure.

### The feed v2: QCF2

A second datagram beside v1, on the same port, exactly 96 bytes, little-endian. v1 stays as it is above and stays the
feeder's default. The slots v1 has mean what they mean there; the rest are the extension family, `CL_XSLOT_*` in
`cl_state.h`.

| bytes | field |
|---|---|
| 0..3 | magic, ASCII `QCF2` |
| 4 | version, 2 |
| 5 | zero |
| 6..7 | u16 flags: b0 to b5 as v1; b6 a_y, b7 odometer, b8 trip, b9 range, b10 outside temperature, b11 engagement, b12 takeover level, b13 takeover time left; b14 and b15 zero |
| 8..15 | u64 seq; one seq runs through both versions |
| 16..23 | u64 the feeder's CLOCK_MONOTONIC in ns, as v1 |
| 24..27 | f32 v, m/s |
| 28..31 | f32 a_x, m/s^2 |
| 32..35 | f32 steering angle, degrees, positive left |
| 36..39 | f32 ctl_v, m/s |
| 40..43 | f32 a_y, m/s^2, positive left (`Vehicle.Acceleration.Lateral`) |
| 44..47 | f32 outside temperature, degrees C (`Vehicle.Exterior.AirTemperature`) |
| 48..51 | u32 odometer, m (`Vehicle.TraveledDistance`) |
| 52..55 | u32 trip, m (`Vehicle.TripMeterReading`) |
| 56..59 | u32 range, m (`Vehicle.Powertrain.Range`) |
| 60..61 | u16 age in ms of the oldest present fast value, saturated at 0xFFFF; 0 when none is present |
| 62..63 | u16 takeover time left, ms |
| 64 | i8 gear |
| 65 | u8 hazard, 0 or 1 |
| 66 | u8 engagement: 0 manual, 1 engaged, 2 ending |
| 67 | u8 takeover level, 0 to 2 |
| 68..95 | zero |

- **The drop rules** are v1's ten for this layout (the reserved bytes are 5 and 68..95, the reserved flags b14 and b15,
  and the age rule is over the fast slots), then three of its own: an engagement above 2; a takeover level above 2; a
  takeover time left without a takeover level. `CL_DROP2_*` and `clfeed.DROP2_CODES` number them alike, in the order they
  are checked.
- **Fast and slow.** The fast slots are v1's periodic ones, a_y, the engagement, the takeover level and its time left:
  they make the age, and the receiver's backstop takes them all as absent. The slow ones (odometer, trip, range,
  temperature) may be written far less often than the feed is sent, so they never enter the age and the backstop leaves
  them: an old odometer value cannot blank the speed. The hazard keeps its v1 rule.
- **In display units** a_y is in cm/s^2, the odometer and the range in whole km, the trip in hundreds of metres, the
  temperature in whole degrees and the time left in whole seconds. The integers are truncated, so none shows more than
  was received; the display ranges are in `cl_state.h`.
- **The step** (`cl_feed_step`) gives a datagram of 96 bytes that begins `QCF2` to `cl_feed2_decode` and every other to
  v1's path, with one seq, one order rule and one restart rule for both. A v2 drop is counted by rule in `ctx.drops2`,
  and the call returns `CL_STEP_DROP2`, which is v1's number for a version that is not taken, so a caller that names a
  result from its v1 table stays inside it. At the receiver each extension slot, the slow ones too, goes stale after
  `CL_STALE_MS` without a datagram that carries it. A takeover time left belongs to the level it came with, and the
  earlier level's is still fresh after a level sent without one: a screen draws it only while `xfresh` and `xpresent` of
  `CL_XSLOT_TAKEOVER_LEFT` are both 1. After a v1 datagram the extension family is absent.
  `cl_step_since_accepted` and `cl_step_since_rejected` give the time since the last datagram of each kind.
- **The feeder** sends v2 with `--feed v2`. The broker mode then reads eleven paths, v1's six and the five above, and
  converts nothing, since the catalogue has them in the units the wire carries. A slow value is sent only while its stamp
  is within `SLOW_AGE_MAX_MS` (5000). [sdv-car-state](../cpp/carstate/README.md) writes the five; a path with no value is
  sent absent. With `--drive-state` it reads two paths more, the engagement and the takeover level, which
  [sdv-drive-state](../cpp/drivestate/README.md) writes from Autoware's own states. They are in a catalogue of their own,
  `sdv/vss/drive-state.json`, which the databroker must be given beside the generated one: on a databroker without it
  every read fails and nothing is sent. Each of the two is sent only while its stamp is within `DRIVE_AGE_MAX_MS` (300). The takeover's time left has no path and is sent absent.
- **The producer's rule**: an engaged state with no takeover level is sent with level 2, in both modes, and the feeder
  counts it (`level_rule`). The cluster never guesses a level.
- `day3-play.jsonl` is the play file for v2; v1 refuses it. Every value in it is simulated. It walks manual, engaged, a
  takeover request at levels 1 and 2 with its time left counting down, manual, a silent gap, and an engaged state that
  names no level.
- The `--render-state` of `cluster-sim` and `qnx-cluster` takes v1 only, and neither prints `drops2`:
  `qnx-cluster --renderer v2` does both.

The vectors are `tests/fixtures/cluster/qcf2-vectors.txt`, written by
`python3 -B sdv/cluster/clfeed.py vectors2 tests/fixtures/cluster/qcf2-vectors.txt`. tests/test_sdv_cluster_feed2.py holds
the C to the Python on them and on a seeded corpus, the step to a model of its own, and the feeder to both feeds. They do
not show a producer beside Autoware, a picture that draws them, the feeder on the Orin or any timing.

## The display units

Each present f32 input is clamped to [-`IN_ABS_MAX`, `IN_ABS_MAX`] (1000, exact in binary32), multiplied once in
binary32, rounded once by `lrintf` in the default round-to-nearest-even mode, and clamped to its display range:

| `cl_state` field | from (`clamp`: to +-`CL_IN_ABS_MAX`) | display range |
|---|---|---|
| `speed_kmh10` | ceil(nextafterf(fabsf(clamp(v)), 0) * 36.0), tenths of km/h, rounded up | 0..`CL_SPEED_KMH10_MAX` (3000) |
| `ctl_kmh10` | lrintf(fabsf(clamp(ctl_v)) * 36.0f), tenths of km/h | 0..`CL_CTL_KMH10_MAX` (3000) |
| `ax_cms2` | lrintf(clamp(a_x) * 100.0f), cm/s^2 | +-`CL_AX_CMS2_ABS_MAX` (2000) |
| `steer_d10` | lrintf(clamp(steer) * 10.0f), tenths of a degree | +-`CL_STEER_D10_ABS_MAX` (900) |

The clamp keeps every product finite and far inside a C long, where `lrintf`'s result would otherwise be unspecified.
The speed is rounded up at each step, so that no display shows less than was received (UN R39, 5.4: the speed shown is never
below the true one, and at the test speeds at most a tenth of it plus 4 km/h above). A binary32 stands for every number
that rounds to it, so the one next below it, toward zero, is the one rounded up (never below the received speed to one
step of the 32-bit value): 50 km/h comes as 13.888889f, a hair
above, and is shown as 50. The digits are `(speed_kmh10 + 9) / 10` in integer arithmetic, the backup source is rounded the
same way, and the needle, the dial's lit part and the strip's bar go to the next place of their scale. The needle takes a
higher speed at once and eases only down to a lower one. `tests/fixtures/cluster/shown-speed.txt` holds the numbers, for
the cockpit app too. The set speed is not the vehicle's speed and stays rounded to the nearest. What the display cannot
know: an error in the received speed itself (tyres, the source's own rounding down) is the vehicle's to correct, and the
dial ends at 240 km/h and the digits at 300, so the vehicle's highest speed must lie below. `cl_state_from_feed` gives the state of a
datagram as just accepted: each present slot fresh, the needle settled at the speed, the mode live, an absent slot's
value 0. `clfeed.py` computes the same in binary64, where the product of two binary32 values is exact, rounded once to
binary32 and then half to even.

## The backup source: QCB1

Beside the feed the cluster takes a second source of two values, the speed and the gear: `sdv-cluster-backup` on the Orin
reads them off the CAN bus itself, with no databroker and no feeder, and sends them to the cluster as QCB1 datagrams.
`cl_backup.h` and `cl_backup.c` are the datagram and the receiver, and `clbackup.py` is their reference.

| file | what it is |
|---|---|
| `cl_backup.h`, `cl_backup.c` | The datagram and the receiver in C: `cl_backup_decode(buf, len, &out)` returns `CL_BACKUP_OK` or the first drop rule broken (`CL_BACKUP_DROP_*`), and leaves `out` as it was on a drop; `cl_backup_rx_step(&rx, now_ms, buf, len)` takes one datagram and `cl_backup_rx_tick(&rx, now_ms)` none, on the caller's clock. Plain C99, integers only: no socket, clock or file. |
| `clbackup.py` | The reference in Python: `encode`, `drop_reasons` and `decode`, `Rx` (the receiver), `Sender` (the sender's rules), and the vector writer: `python3 -B sdv/cluster/clbackup.py vectors tests/fixtures/cluster/qcb1-vectors.txt`, and `check FILE` to compare. |
| `../cpp/clbackup/` | The sender, `sdv-cluster-backup`, in C++ (built as `../cpp/README.md` says), and the test driver of its core. |

- **The datagram** is 32 bytes, little-endian, to UDP port 7193: the magic `QCB1`, the version 1, the flags (b0 speed, b1
  gear, b2..b7 zero), a u16 age in ms of the older present value, a u64 seq from 1 at each sender start, the sender's
  CLOCK_MONOTONIC in ns (for the order rule), the i32 velocity in mm/s, the i8 gear, and bytes 29..31 zero. An absent
  slot is zero. The hazard is not in it: it is not on the bus.
- **The drop rules**, in this order: a wrong length, magic or version, a reserved flag, a non-zero reserved byte, a non-zero
  byte in an absent slot, an age with no value present, seq 0. The receiver adds the feed's order rule (`cl_order`, below) with
  its times: one run of one sender is followed at a time, and any run is taken once `CL_RESTART_MS` (1000) passed. A drop changes its
  counter and nothing else. These checks are input validation, not integrity or authentication.
- **Freshness**: a value is fresh while its age at the send and the time since the datagram was accepted are together below
  `CL_STALE_MS` (500) ms. One that the last accepted datagram did not carry is not fresh at once, and a value not fresh is
  0. The speed is in `speed_kmh10`'s unit, the same number the feed's speed gives for the same CAN frame.
- **The sender**: `sdv-cluster-backup --can IFNAME --bind ADDR --to ADDR [--port 7193] [--seconds S]`, or `--sources`. It
  only reads the bus (the two frames of `sdv/vss/slice.dbc` that carry the values), takes a frame's age from the kernel's
  receive time, and sends one datagram each 100 ms with the values at most 250 ms old, also when it has none. `ADDR` is an
  IPv4 literal in loopback or RFC 1918. Exit status 0 on SIGTERM, SIGINT or after `--seconds`, 1 when the interface is
  missing or goes away or a socket cannot be opened, 2 on a refused argument.

What it is: a second path from the same simulated bus. The CAN provider, the databroker and the feeder can fail on one
path and leave the other. What both paths still share: the player and its recording, the interface (`vcan0`), the Orin
itself, the network and the switch, the Pi 4 and the cluster process. It carries no value the feed does not have. The two
paths carry the same values only where the stack plays a recording onto the bus (`replay --feed vcan`). `up --feed ros`
never uses `vcan0`: the platform is then fed from the driving stack's topics, and `sdv_backup_node` ([sdv/scenenode](../scenenode/README.md),
"The backup's node") reads the two values off them and sends the same datagram, one of the two senders at a time. `--feed dumpfile`
replays inside the provider: there no backup has a value to send, and a lost feed leaves the cluster with no data.

`tests/test_sdv_cluster_backup.py` and `tests/test_sdv_clbackup_cpp.py` do not show: the Orin, a real CAN bus, the cluster
drawing the backup or choosing it, the QNX build, a value's true age when its frame came before the kernel had begun to
stamp (it is then taken as younger than it is, until the next frame), any timing or any safety property.

## The cluster link: QCS1

The cluster can be split across the QNX Hypervisor's two QNX domains: a QNX guest takes the feed and runs the feed
step, and publishes the resulting `cl_state` once per frame period as the QCS1 record; the QNX host reads the record
and draws it with the unchanged renderer (`qnx-cluster --source link`, below). The split has run on the Raspberry Pi 4
over the shmem form, functionally; the Pi 4's card now has no QNX guest, and its host draws the feed. `cl_link.h` and
`cl_link.c` are the record and the rules both sides keep, and `cllink.py` is their reference.

- **The record** is 72 bytes, little-endian, not the feed's 48 and not a monitor frame's 64: the magic `QCS1`, the
  version 1, the mode (0 NO DATA, 1 live), the present and the fresh bits (b0..b5 the slots, b6 and b7 zero), a u64 seq,
  the guest's CLOCK_MONOTONIC in ms at publish (for logs, never compared with the host's clock), the five i32 values in
  display units (the needle among them), the i8 gear, the hazard byte, and bytes 46..71 zero. It carries no monitor
  verdict, no address and no system figure.
- **The refusal rules**, in this order: a length other than 72, a wrong magic or version, a mode other than 0 or 1,
  b6 or b7 set, a non-zero reserved byte, a value outside its `cl_state.h` display range, a needle outside
  0..`CL_SPEED_KMH10_MAX`, a hazard byte other than 0 or 1. A refused record is counted under the first rule it breaks
  and changes nothing else.
- **The stale rule** is the link hop's own, beside the feed step's `CL_STALE_MS` in the guest: the host draws the last
  accepted record's state while less than `CL_LINK_STALE_MS` (500) ms has passed since it was accepted, and the zeroed
  `cl_state` (NO DATA) from then on, so a dead guest process, a stopped guest or a broken link shows NO DATA, never the
  last values.
- **The udp form** (to the host's port 7192): a record whose seq is not above the last accepted one's is refused, unless
  `CL_LINK_RESTART_MS` (1000) ms or more passed since the last acceptance (a guest restart, counted).
- **The shmem form**: the region, `CL_LINK_SHM_BYTES` (80) bytes, holds a u64 lock counter and the record after it. The
  guest, its sole writer, makes the counter odd, writes the record, and makes it even; the host takes a copy only when
  the counter read before and after it is the same, even and new. The first counter a host meets is seen and not
  drawn, so a record left by a guest that died before the host started is never drawn.

The link's checks are input validation, not integrity protection: they keep a malformed or old record off the screen,
and prove nothing about who wrote it.

### Its tests

[tests/test_sdv_cluster_link.py](../../tests/test_sdv_cluster_link.py) holds the record and the rules: the layout, each
refusal rule and its order, the link rules on a fake clock by scenarios written by hand, and the vectors,
[tests/fixtures/cluster/qcs1-vectors.txt](../../tests/fixtures/cluster/qcs1-vectors.txt), rewritten with
`python3 -B sdv/cluster/cllink.py vectors tests/fixtures/cluster/qcs1-vectors.txt`. The C is built with gcc
(`-Werror -Wpedantic`, at `-O0` and `-O2` and under the sanitizers where gcc links them) and agrees with `cllink.py` on
every vector; the sequence lock runs across two processes on a POSIX shared-memory object. It needs gcc on Linux and
skips without it, or fails under `SDV_REQUIRE_GEN=1`.

What these tests do not show: the region under the QNX Hypervisor, the memory ordering on aarch64 (the two-process run
is on x86_64), any timing, and any safety property.

## The renderer

`cl_render(canvas, state, t_ms)` draws a `cl_state` into a `cl_canvas` the caller owns: a pointer, the width, the
height and the stride in pixels, 32 bits a pixel. It is plain C99, integer arithmetic only, with no clock read, socket
or Screen call. It is a pure function of (state, t_ms): every visible pixel is written, the stride's padding never,
and `t_ms` selects only the hazard telltale's blink phase. It returns 0, or -1 with nothing written for a canvas it
does not draw on (a NULL pointer, a width outside 320..16384 or a height outside 120..16384, a stride below the width)
or a NULL state.

- **The pixel.** Each pixel is `0xFFRRGGBB` as a `uint32_t`, so on a little-endian host its bytes are B, G, R, 0xFF.
  The display buffer's channel order is the back end's to set: `cl_canvas_swap_rb` exchanges red and blue in every
  pixel where the buffer wants them the other way round.
- **The layout.** It is drawn on a design canvas of 320 x 120 units, at one scale for both axes, the smaller of width
  / 320 and height / 120, with the design box centred and background around it. At 320 x 120 a unit is a pixel; at
  1920 x 1080, the first display size, a unit is 6 pixels, with 180 rows of background above the box and below it. No
  resolution is compiled in, but the design canvas is the smallest drawn: below it a unit is less than a pixel, the
  letters (SIM among them) and the small digits are no longer drawn whole, and two set speeds can share their digits'
  pixels, so `cl_render` and the dump refuse such a size.
- **The letters** come from `cl_glyphs.h`, drawn for this project cell by cell; no font file and no bitmap font from
  any source is used, so no font licence is involved. **The speed** is seven-segment digits drawn as filled
  polygons.
- **The sine table** that turns the needle, the ticks and the set-speed marker is `cl_sine.h`, written by
  `clsine.py`: sin of each whole degree from 0 to 90, times 16384, rounded. `cl_render.c` folds the other quadrants
  onto it and interpolates in tenths of a degree.
- **The palette.** No pixel channel is a printable ASCII byte (32..126) or a UTF-8 lead byte (194..244), so no run of
  a PPM's bytes reads as text to the tree's identifier scan, which reads every file under `tests/` as UTF-8; the
  background's red is 0, so every PPM holds a NUL byte and git takes it as binary.

What it draws, by the display rules of `cl_state.h` ("live" is mode `CL_MODE_LIVE`; under NO DATA every element is
drawn as in its last column):

| element | from | drawn while | otherwise |
|---|---|---|---|
| the speed, `(speed_kmh10 + 9) / 10` km/h, never below it, with km/h under it | `speed_kmh10` | `fresh[CL_SLOT_V]` and live | "--" in grey |
| the needle, on a dial of 0..300 km/h over 240 degrees, a tick every 10 km/h and a figure every 30 | `needle_kmh10` | `fresh[CL_SLOT_V]` and live | hidden |
| the gear: P R N D with one lit, N for 0, D for a forward gear, R for a reverse gear; P is never lit, since the gear has no park value | `gear` | `fresh[CL_SLOT_GEAR]` and live | "--" in grey |
| the steering bar from its zero mark, positive (left) to the left | `steer_d10` | `fresh[CL_SLOT_STEER]` and live | "--" in grey |
| the acceleration bar from its zero mark, positive (forward) upward | `ax_cms2` | `fresh[CL_SLOT_AX]` and live | "--" in grey |
| the set speed: a marker on the dial and a readout beside its icon, `(ctl_kmh10 + 5) / 10` km/h, to the nearest | `ctl_kmh10` | `fresh[CL_SLOT_CTL_V]` and live | the readout "--" in grey, the marker hidden |
| the hazard telltale: red by the blink while `hazard` is 1, not drawn in the blink's dark half nor while it is 0 | `hazard` | `present[CL_SLOT_HAZARD]` and live | "--" in grey |
| NO DATA, in amber | `mode` | `CL_MODE_NO_DATA` | not drawn |
| SIM | | always: every value shown is simulated | |

A value outside its display range is drawn at the range's edge, the marker and the readout alike. A `present`,
`fresh` or `hazard` byte that is not 0 counts as 1, and any mode but `CL_MODE_LIVE` is NO DATA, so a mode byte that is
neither never draws a value. The blink is lit for the first half of each 1.5 Hz cycle (`CL_HAZARD_BLINK_MHZ`), counted
from `t_ms` 0: lit while (3 x `t_ms`) mod 2000 is below 1000.

**The dump.** `cl_render_dump(canvas, state)` is the render of `state` with the needle settled at its target (the
speed) and the blink at its lit phase (`t_ms` 0). `cl_dump_ppm(f, state, width, height)` draws that into a canvas of
its own and writes it to `f` as a PPM; the back end opens and closes `f`. The triggers that ask for a dump
(`--render-state` and SIGUSR1) are the back ends' (cluster-sim and qnx-cluster). `cl_ppm_write(f, canvas)` writes a
binary PPM of any canvas of 1..16384 on a side: `P6`, the size, 255, then R, G and B of each visible pixel, row by
row. It flushes `f` and returns -1 when a write or the flush fails, and stops after the header when the header's write
fails; the back end still checks `fclose` after a dump.

### Its tests

[tests/test_sdv_cluster_render.py](../../tests/test_sdv_cluster_render.py) holds the renderer, its tables and its
fixtures.

- **The goldens**, under [tests/fixtures/cluster/render/](../../tests/fixtures/cluster/render/): nine states (no
  data, parked in N, moving in D, reversing in R, the hazard telltale lit and dark, one stale slot, the set-speed
  marker, and "feeder alive, stack frozen": every periodic slot "--", the hazard held, no NO DATA), each drawn by
  `cl_render` at a fixed `t_ms` with the needle settled. Each is committed as a 320 x 120 binary PPM (115,200 bytes
  of pixels) and held byte for byte; at 1920 x 1080 each is held by its sha256 in `manifest-1920x1080.sha256`, in
  `sha256sum` form under the name `NAME-1920x1080.ppm`, and never committed. A board's 1920 x 1080 dumps saved under
  those names are checked by `sha256sum -c manifest-1920x1080.sha256` beside the goldens, and overwrite none of them;
  the test does exactly that with its own renders. On a mismatch the new render is written to pytest's temporary
  directory for viewing. `states.txt` lists each state with its `t_ms`, whether a dump draws it, and the 48-byte
  datagram that gives it as just accepted (every state but no data has one, and the test holds the C decoder's state of
  it to the same golden). hazard-dark cannot come from a dump (a dump is at `t_ms` 0); no-data has no datagram, but a
  dump of a state under NO DATA equals its line. hazard-dark equals moving-d byte for byte by design: the dark phase of
  hazard 1 draws what hazard 0 draws, and the phase itself is held by the blink test. After a deliberate change of the
  renderer they are rewritten with `python3 -B tests/test_sdv_cluster_render.py regold` (gcc on Linux).
- **The display rules**, each as an equality or a difference of renders (of the readout's pixels only, where the
  marker moves too): a value is not drawn while its slot is not fresh or the mode is NO DATA, the needle and the marker
  point at their values (pixels at 1920 x 1080 from the design's geometry), the bars' signs, the gear's letters, the
  speed's and the set-speed readout's rounding and range, bytes other than 0 and 1 and modes other than live, the
  telltale's three looks, and the blink over every ms of two seconds.
- **The canvas and the dump**: a canvas filled first gives the same pixels, the padding is never written, the dump is
  the render with the needle settled and the blink lit, in a canvas of its own and (`cl_render_dump`) on a caller's
  canvas with padding, the PPM writer's bytes, a write that fails at the header, at a pixel or only at the flush (to
  `/dev/full` through a buffer larger than the PPM), the swap, the refusals, the smallest and the largest canvas drawn
  (320 x 120, and 16384 on a side), every whole speed and set speed with digits of its own and SIM whole at 320 x 120,
  321 x 121 and 400 x 150, the palette, and the layout in proportion at six sizes.
- **The tables**: `cl_sine.h` is what `clsine.py` writes now, each entry is held to a reference written in the test
  with fractions, and the C lookup folds and interpolates within 2 of the true sine; `cl_glyphs.h` holds exactly the
  letters drawn, each 7 rows of 5 cells.
- **The build**: gcc with `-std=c99 -Wall -Wextra -ffp-contract=off -Werror -Wpedantic`, at `-O0`, at `-O2`, and at
  `-O1` under `-fsanitize=address,undefined -fno-sanitize-recover=all`, so an overrun or undefined behaviour fails the
  test that reaches it, into pytest's temporary directory, linked with `cl_feed.c` and `-lm` for the decoder's part;
  every test through the test's driver runs on all three builds, and the sanitizer build is skipped where gcc does not
  link and run it.
  On x86_64 and aarch64 `cl_render.c` also builds with `-mgeneral-regs-only`, so no float is in it. It needs gcc on
  Linux and skips without it, or fails under `SDV_REQUIRE_GEN=1`.

## The renderer v2

The renderer v2 is a prototype of the settled look, beside the renderer above and not in place of it: qnx-cluster
takes `--renderer v1|v2`, and v1 is the default, its frames and dumps unchanged. cluster-sim draws v1 only:
cluster_sim.c takes no `--renderer` (its source is pinned unchanged by the QNX tests), and the v2 goldens come from
the tests' own driver instead.

`cl_r2_draw` (`cl_r2.h`; its arguments the renderer, the canvas, the view, `t_ms`, `anim_q`, the level, whole or dirty,
and the rectangles written) draws a `cl_view` into a canvas of the renderer's size: plain C99, integer arithmetic only
(`-ffp-contract=off`), with no clock read, socket, signal or Screen call. Its pixels are a pure function of (view, t_ms,
anim_q, level): `t_ms` selects only the hazard's blink phase (1.5 Hz, lit from 0: the arrows and the amber edge pulse),
and the place of the NO DATA card's spinner (8 steps a second), `anim_q` the layout from manual (0) to autopilot (1000)
and the accent with it, and `level` the detail level. The
design is 1920 x 1080, drawn one pixel a design pixel and centred on a larger canvas; a smaller canvas is refused,
since the glyph atlases are fixed sizes. The view is the renderer's whole input, each number clamped to its range
(`cl_r2.h`) where it is drawn; `cl_show.c` makes it from the mode and the two sources (The cluster's program under v2).

- **The static layer.** Everything that does not move is drawn once per renderer into buffers of its own, and never
  again: the night, the horizon's glow, the road from one edge of the screen to the other with its shading and fade, the
  light under the car and under the dials, and over them the gauge face, the G-ball rings (1, 2.5 and 5 m/s2 on a
  square-root scale), the telltale places, the hairlines and the labels. The dials lie over the scene: the road has no
  box of its own. There are three: the manual layout, the same dimmed (NO DATA and the bulb check, which have the manual
  layout whatever `anim_q` says) and the autopilot layout.
  A whole frame copies the static layer and draws every part of the frame once over it; a dirty frame restores, for
  each of the layout's dirty rectangles, that rectangle from the static layer and draws every part again clipped to
  it. The two are equal only while nothing per frame is drawn outside the rectangles, which the tests hold over the
  budget script at every level and at the values' edges. `cl_r2_frame` picks whole or dirty by whether the canvas's
  pixels hold a frame of the same layout, dimmed or not, and level. Between the layouts every frame is whole, over a
  cross-fade of the two static layers: the scene's road fades between its two framings while the frame's parts move.
- **The ego car** is two small pictures with an opacity, one for each layout's camera, drawn beforehand from
  a body of our own in `clcar_draw.py` (no maker's model, mark or picture; a glass roof, two round lamps a side) and
  packed by `clcar.py` into `cl_car_ego.h`, which is compiled in.
  `python3 -B sdv/cluster/clcar.py write sdv/cluster/cl_car_ego.h` rewrites it and needs numpy; nothing else does. The
  header carries a stamp of both programs and of itself, which a test checks without drawing. Dimmed under NO DATA, outlined amber while the hazard is on.
- **The gauge's lit part** comes from a table, made once, of each pixel's place on the scale: the segments the needle has
  passed, their glow and the sweep behind the needle take one pass over it.
- **Glows** are drawn from sprites, a falloff table per size built with the renderer; they change no pixel. With the
  static layers, the atlases, the car and the gauge's table they are all the memory the renderer asks for: no frame
  allocates.
- **The detail levels 0, 1 and 2.** Level 2 draws the full QM scene, level 1 no buildings and flat silhouettes, level 0
  no QM scene: the QM-missing look by design. The safety layer (values, telltales, cards, chips, tags, edges) is the
  same at levels 0, 1 and 2; only the QM area differs. The levels differ in detail only: none draws the QM layer at
  half rate, since that layer is to move to the GPU and this renderer stays as the fallback. qnx-cluster draws level 2,
  or the one `--level` names.
- **The speed between the layouts.** The dials and the side strips fade into each other; the speed's digits, or their em
  dash, are drawn at full strength in exactly one place, the dial's below `anim_q` 500 and the side strip's from it,
  in both directions.
- **The glyphs** are Inter 4.1 (SIL Open Font License 1.1, [fonts/OFL-Inter.txt](fonts/OFL-Inter.txt); Inter
  declares no Reserved Font Name). `fonts/inter-outlines.txt` holds the outlines of the characters the renderer
  writes, taken once from the release archive's static TTFs by `clfont.py extract`; `cl_font_inter.h` is their atlases,
  4-bit coverage run-length coded, written from them by
  `python3 -B sdv/cluster/clfont.py write sdv/cluster/cl_font_inter.h` with integers only; no font file is vendored.
- **The goldens.** `tests/fixtures/cluster/render2/manifest-1920x1080.sha256` holds a sha256 a look; no PPM is kept.
  After a deliberate change of the renderer it is rewritten with `python3 -B tests/test_sdv_cluster_r2.py regold`.

`--budget-check LEVEL` (0, 1, 2 or all) plays the budget script (`cl_budget.h`: every look, both blink phases, the
autopilot animation and takeover 1's return animation, 60 s of frames at the 40 ms period) back to back through v2
into the display's buffers, times each frame on the platform's clock, and prints only its verdict, one line a level:
`CLB L<n> PASS` or `CLB L<n> FAIL`. A level passes at no more than 1 frame in 100 over the period, with the safety
layer drawn in every frame: that term reads the renderer's statement that it drew the layer, not a check of pixels,
and v2 states it in every frame. No frame time or count is printed or kept: a figure of it is never written to a file.
Its tests run on a fake clock; the check has not been run on a board, and its verdict on any other host times that
host.

Not checked on the board: a dirty frame rests on Screen keeping a posted buffer's pixels as v2 drew them until that
buffer is drawn again. A dump of the shown buffer has to be compared with v2's whole draw before v2's verdict is taken.

qnx_cluster.c posts the whole buffer each frame, and so does the budget check: the post of the dirty rectangles alone is
not built; it would change how the window is posted. A whole post can only make the check harder.

What this does not show: that a display shows these pixels, any timing of the renderer (the budget check is not run on
a board), the post of the dirty rectangles, or any safety property. Of the settled design, the buildings' slabs, the
traffic light's place and the speed-limit sign are not drawn, and the scene is the QM-missing look: no scene feed
comes to this program.

## The guest: qnx-cluster-guest

`qnx-cluster-guest` is the half of the split cluster that runs in a QNX guest: beside the safety monitor and without
touching it, it owns the cluster's logic (the decode, the order rule, each slot's freshness, NO DATA and the needle)
and publishes the resulting `cl_state` once per frame period as a QCS1 record (`cl_link.h`) for the QNX host, which
draws it; the guest draws nothing and calls no Screen function. It is two files of its own: `qnx_cl_guest.c` holds the
shared-memory factory and `main`, and `cl_guest.c` (with `cl_guest.h`) holds the rest in POSIX, so the tests run that
part on Linux behind a region of their own. The feed step and the record are `cl_step.c`, `cl_feed.c` and `cl_link.c`,
unchanged.

- **`qnx-cluster-guest [--link shmem|udp] [--to ADDR] [--selftest]`**. `--link` is shmem by default. `--to` is the
  host's address on the UDP form: required with `--link udp` and refused with shmem, an IPv4 literal in loopback or
  RFC 1918, each part with no leading zero; no name is resolved. A refused command line (an unknown word, an option
  twice or without its value, a wrong `--link` or `--to`) exits 2, opens nothing, and no argument's value is printed.
- **The feed**: one UDP socket bound to every address of the guest at port 7190 (the monitor's ports are others).
  `poll()` waits for a datagram or the next publish, one each `CL_GUEST_PERIOD_MS` (40). Each pass reads at most
  `CL_GUEST_DRAIN_MAX` (64) datagrams, and none once SIGTERM or SIGINT has come; each goes with its own length to
  `cl_feed_step` on CLOCK_MONOTONIC less the start. Each period calls `cl_tick` and publishes the state at that time,
  whether a datagram came or not, so a feed that falls silent is published as stale slots and then NO DATA, never as
  its last values. The two values are `cl_guest.h`'s own (the same as `cl_app.h`'s, which it does not include).
- **The shmem form**: the region `cl-qcs1`, one page, made through the factory the guest's `.qvmconf` places at
  `0x1c050000`, by `qvm/guest_shm.h`'s calls, read from the SDP at build time and never copied here. `cl_link.h`'s
  layout is at offset 0 of the region's data, and each publish is `cl_link_shm_publish`'s, as it is. A region smaller
  than that layout exits 1. The data is taken to begin one page into the region, past a control page. The form has run
  on the Pi 4 under the QNX Hypervisor, functionally; the region's caching was not checked apart from that. The
  region's size there is the size asked for, not read back, so the rule on a smaller region holds on the Pi by the
  one-page constant only; what the guest sees of a region of another size made first by a host is not checked.
- **The UDP form**: each publish is one record of `CL_LINK_BYTES` sent to `--to` at port 7192, the seq from 1 at each
  start and up by 1 at each publish, from a non-blocking socket. A send that fails or would block is not counted,
  and the guest goes on.
- **`--selftest`**, for the link's first check on a board: no feed socket is opened, and each period publishes the
  moving-d golden's state (the state `cl_feed_step` makes at time 0 from that golden's datagram, the needle at the
  speed), never through `cl_tick`, so it stays live; only the seq and the guest's ms change. A host that draws it
  dumps the moving-d golden of `tests/fixtures/cluster/render/manifest-1920x1080.sha256`.
- **The lines**: `qnx-cluster-guest: ready` once the link is open and (but under `--selftest`) the feed socket bound.
  SIGTERM or SIGINT ends it with exit 0 after one line of counts, the drop names as `cluster-sim` prints them
  (`qnx-cluster-guest: published N accepted N restarts N dropped length N ... order N`). A region that cannot be opened
  or is too small, a socket that cannot be opened, a clock or `poll()` that fails, and a platform's frame period
  outside 1..60000 ms exit 1. It prints no value it publishes and no address.

**The build** is `guest.mk`'s: `make -f guest.mk qnx-cluster-guest OUT=DIR` builds `qnx-cluster-guest` with `qcc
-Vgcc_ntoaarch64le`, `-std=c99 -Wall -Wextra -ffp-contract=off -O2`, from `qnx_cl_guest.c`, `cl_guest.c`, `cl_step.c`,
`cl_feed.c` and `cl_link.c`, linking `-lsocket -lm`, on the PC once the SDP's environment is sourced; without it the
target stops before any compiler runs. `guest.mk` includes the `Makefile`, so `OUT` and its refusals are the
`Makefile`'s, and the default goal is still `cluster-sim`. `qnx-cluster-guest` is built with the SDP's compiler
against its factory header: it is QNX-derived and is never committed, and no CI job builds it. No makefile builds a
Linux binary of the guest.

### Its tests

[tests/test_sdv_cluster_guest.py](../../tests/test_sdv_cluster_guest.py) holds the guest and `guest.mk`.

- **The source**, read as text: `cl_guest.c` includes C99, POSIX and the cluster's own headers only, and
  `qnx_cl_guest.c` alone the factory header; no file of the guest names Screen or a header of the safety monitor's;
  CLOCK_MONOTONIC is the one clock and the C is integer only; the design values, the drain's bound and stop flag,
  the factory's address and names, and `main`'s ports and period.
- **`cl_guest.c` on Linux**, built with gcc (`-Werror -Wpedantic`, at `-O2` and under `-fsanitize=address,undefined`)
  behind a platform written in the test (the region a POSIX shared-memory object, loopback and ephemeral ports): every
  refusal, each address range's ends, the drain one pass at a time, a record each period read by the link's reader on
  both forms (NO DATA, then the feed's state, then NO DATA after the feed falls silent; on the UDP form the count of
  records and their spacing within wide margins of the period, and each mono_ms inside the test's own CLOCK_MONOTONIC),
  no `poll()` that spins while no feed comes, a flood that outruns the drain starving neither the publishes nor the
  stop, `feed.py play` through the guest to the link's reader on both forms, `--selftest` on both forms (moving-d's
  state, live, with the feed's port held elsewhere, and its dumps equal to the moving-d golden), the stop signals and
  the counts line, and each exit 1.
- **`guest.mk`**, with make: `make -n -f guest.mk qnx-cluster-guest` names qcc with the flags, the sources and the
  libraries; the target stops without the SDP's environment; an `OUT` inside the repository is refused; the default
  goal is still `cluster-sim`.
- They need gcc and make on Linux and skip without them, or fail under `SDV_REQUIRE_GEN=1`.

What these tests do not show: that `qnx-cluster-guest` builds (that is the qcc build on the PC, outside CI) or runs on
QNX; the factory, the region's layout and caching attributes, or a host's attach to it under the QNX Hypervisor; the
guest's network under the hypervisor; the host's drawing; any timing (the tests' sleeps are margins); and any safety
property: the cluster judges nothing, and the link's checks are input validation, not integrity protection.

## The feed step and cluster-sim

The feed step turns the stream of datagrams into the `cl_state` the renderer draws. `cl_feed_step(&ctx, now_ms, buf,
len)` takes one datagram and `cl_tick(&ctx, now_ms)` none; each first brings the state to `now_ms`, which is the
caller's clock in ms (the back ends hand it CLOCK_MONOTONIC), so a test steps it and the step itself reads no clock. A
call with an earlier `now_ms` than one before is taken at the latest seen. `cl_step_init` sets up a `cl_step`, and a
zeroed one is the same.

- **The decode and the drop counters.** Each datagram goes through `cl_feed_decode`; a drop is counted in
  `ctx.drops[CL_DROP_*]` under the first rule it breaks and changes nothing else. A dropped datagram is no datagram:
  it keeps no slot fresh and holds off no NO DATA. `ctx.accepted` counts the accepted ones.
- **The order rule** (`cl_order`, `clfeed.order`). One run of one feeder is followed at a time. In a run seq counts up by 1;
  the datagram's `mono_ns` is the sending host's own clock and goes on from one run to the next. Dropped and counted under
  `CL_DROP_ORDER`, the number after `cl_feed.h`'s rules, are a late datagram, one of the feeder's earlier run (its clock is
  behind, or its seq is further on than one run counts in that time) and one of another host (its clock is behind, or more
  than `RESTART_MS` further on than the time that passed here). A feeder that started again is taken once `TAKEOVER_MS`
  (250) passed since the last accepted datagram, which is before NO DATA, and counted in `ctx.restarts`; sooner it is a second
  feeder beside the first, and dropped. Once `RESTART_MS` (1000) or more passed since the last accepted datagram any run is taken: a host that
  started again, whose clock is back near zero, waits no longer than that. Of two feeders that both send, on one host or on two, the one
  accepted first is followed for as long as it sends; which host may send is `--feed-peer`'s.
- **A run that is live** (`cl_run_take`, `clfeed.Run`; `cl_feed_step_live` and `cl_backup_rx_live`, which `qnx-cluster` calls, and
  the vehicle view). A run is one sender's: its address and port. A new one, at the start or after `RESTART_MS` of silence, is
  held back until it has lasted `PROVE_MS` (50) here, so a real start is shown with its second datagram, one tick later. A datagram
  whose sender's clock ran on by over `AHEAD_MS` (200) more than this host's has waited somewhere and is not taken. So old
  datagrams that come together into a silence are never shown. The wait of `TAKEOVER_MS` runs from read to read, so a cluster that
  was late to read can take another sender's datagram first though the followed one's lie behind it. The followed run takes its
  place back with its next datagram, within `RESTART_MS`, and the cluster draws only once it has read what waited: a stall draws nothing of
  the other one, a loss of two or more of the feeder's datagrams in a row does until its next one. When loss and
  late read add up to `RESTART_MS`, the other one is followed for as long as it sends. Not told from a live feeder: a recording played at its own pace, and
  old datagrams that come as far apart as they were sent. `cluster-sim` and `qnx-cluster-guest` keep the plain rule.
- **`STALE_MS` (500), per slot.** An accepted datagram, after the receiver's backstop, refreshes each slot present in
  it. A periodic slot stays fresh, with its last value, until `STALE_MS` after it was last refreshed, whether or not
  the last datagram carried it; then it is not fresh, its value is 0, and the renderer draws "--". With no datagram
  accepted for `STALE_MS`, or none yet, the state is the zeroed `cl_state`: NO DATA, the needle hidden.
- **The hazard's own rule.** The hazard follows the last accepted datagram with no age bound: present, with its byte,
  while that datagram carried it, and not known ("--") as soon as one comes without it or under NO DATA. The feeder is what
  leaves it out: once the lamp's provider has written nothing for `SLOW_AGE_MAX_MS` (see the feeder's age bound).
- **The needle.** While the speed is fresh and the mode live, `needle_kmh10` is never below `speed_kmh10`: up
  at once, and down each ms by a
  fiftieth of the distance (`CL_NEEDLE_EASE_MS`, 50), truncated, and by at least 1, in integers. It never passes its
  target, settles from anywhere in the display range within 300 ms, and is the same however the ms are split between
  calls. It is put at the speed at once when the speed becomes fresh, and is 0 while hidden.

`cluster-sim` (`cluster_sim.c`) is the Linux back end. It is built from `cluster_sim.c`, `cl_step.c`, `cl_feed.c` and
`cl_render.c` with the flags below and `-lm`.

- **`--render-state FILE --dump PATH [--size WxH]`**: one shot, with no socket and no clock read. FILE must be one
  48-byte datagram, taken as just accepted (a datagram the decode drops is refused), and the dump of its state, with
  the needle settled and the blink lit, is written to PATH as a PPM. The size defaults to 1920 x 1080.
- **`--listen ADDR [--port PORT]`**, ADDR an IPv4 literal in loopback only: one UDP socket bound there (the port
  defaults to 7190), `cluster-sim: ready` printed once bound, and every datagram passed to `cl_feed_step` on
  CLOCK_MONOTONIC at its own receive; before each frame every datagram waiting is read, so none waits behind a slow
  frame. Each `--period-ms` (100 by default) it calls `cl_tick`, and with `--frames DIR` writes
  `DIR/frame-NNNNNN.ppm`, up to `--max-frames` (600 by default). At SIGTERM or SIGINT, or after `--seconds`, it writes
  the dump of the state as it then is to `--dump`'s PATH, prints one line of counts (`cluster-sim: accepted N restarts
  N dropped length N ... order N`) and exits 0. The counts go to stdout only; the cluster draws no counter.
- `--size WxH` is taken from 320 x 120 to 16384 x 16384, the renderer's bounds; outside them, or malformed, it is
  refused and nothing is drawn. A refused command line, FILE or option exits 2 and writes nothing, and no argument's
  value is printed; a dump or frame that cannot be written, or a socket that cannot be opened, exits 1.
- For a live check on the PC, `feed.py play FILE --bind 127.0.0.1 --to 127.0.0.1 --port PORT` feeds a `cluster-sim
  --listen 127.0.0.1 --port PORT`.

### Its tests

[tests/test_sdv_cluster_step.py](../../tests/test_sdv_cluster_step.py) holds the step and `cluster-sim`.

- **The step, on a stepped clock**, through a driver written in the test: each drop rule counted apart, the order
  rule and `RESTART_MS` (counted from the last accepted datagram, not from a dropped one), each slot's `STALE_MS` and
  NO DATA at their edges, the hazard's own rule, the backstop through the step, the needle's per-ms rule, its split
  calls and its settling, and a clock that steps back. A reference model written in the test is held to the C on a
  seeded corpus of streams.
- **Streams to the goldens.** Datagrams driven through the step reach the renderer's stale-slot, "feeder alive, stack
  frozen" and no-data goldens, byte for byte at 320 x 120 and by the manifest at 1920 x 1080, and each datagram
  golden through one step is its state as just accepted.
- **`cluster-sim`**: `--render-state` against each golden at 320 x 120 and the manifest at the default size, a
  datagram over the backstop drawn as the frozen golden, and every refusal; over UDP on 127.0.0.1, on an ephemeral port
  the test chooses and never 7190, datagrams from the test and from `feed.py play` drive it to the stale-slot and
  frozen goldens, each drop is counted (an empty and an oversized datagram as length), the first frame is no data,
  `--max-frames` holds, every datagram is stepped while the frames are far slower than the datagrams, and `--seconds`
  ends the run with the dump; the socket is bound to ADDR itself (on 127.0.0.2 it takes no datagram sent to
  127.0.0.1), and addresses outside loopback are refused.
- **The build**: gcc with `-std=c99 -Wall -Wextra -ffp-contract=off -Werror -Wpedantic`, at `-O0`, at `-O2`, and at
  `-O1` under `-fsanitize=address,undefined -fno-sanitize-recover=all`, into pytest's temporary directory; the UDP
  tests run the `-O2` build. The step's C calls no clock, socket or Screen function, and only `cluster_sim.c` reads
  CLOCK_MONOTONIC. It needs gcc on Linux and skips without it, or fails under `SDV_REQUIRE_GEN=1`.

What these tests do not show: the QNX back end and its build, that a display shows these frames, any timing (the
UDP tests' sleeps are margins), and the feeder on the Orin.

## The QNX back end: qnx-cluster

`qnx-cluster` draws the cluster on the Raspberry Pi with QNX's Screen, from the feed on port 7190, or with `--source
link` from the guest program's QCS1 record (below). What follows is v1's program, and v2's where not said otherwise;
what `--renderer v2` adds is under The cluster's program under v2. It is two files of its own: `qnx_cluster.c` holds
the Screen calls and the attach of the link's region and nothing else, and `cl_app.c` (with `cl_app.h`) holds the rest
of the program in POSIX, so the tests run that part on Linux behind a display of their own. The decode, the feed step,
the renderer and the link are `cl_feed.c`, `cl_step.c`, `cl_render.c` and `cl_link.c`, unchanged.

- **`--render-state FILE --dump PATH [--size WxH]`**: one shot, as `cluster-sim`'s. FILE must be one 48-byte datagram
  (with `--renderer v2` a 96-byte one is taken too, and the dump is v2's),
  taken as just accepted (a datagram the decode drops is refused), and the dump of its state, with the needle settled
  and the blink lit, is written to PATH as a PPM. No display, socket, signal or clock is touched. The size defaults to
  1920 x 1080.
- **The routes**, `--route window|pixmap` (window by default), are the two ways of software drawing into Screen's own
  buffers: `SCREEN_FORMAT_RGBX8888`, `SCREEN_USAGE_WRITE | SCREEN_USAGE_NATIVE`, two window buffers. The window route
  draws each frame into the window's free render buffer and posts it; with `--scene gpu` it draws into one buffer of the
  program's own and copies the whole frame, since a frame reads back what it blends over and Screen's buffers are asked for
  to be written ([tests/test_sdv_cluster_screen.py](../../tests/test_sdv_cluster_screen.py) holds it). The pixmap route draws into a pixmap's buffer,
  blits the whole of it into the window's render buffer and posts with `SCREEN_WAIT_IDLE`, which returns once the
  display shows the post, so the blit has read the pixmap before the next frame writes it. The buffers are `--size`, or
  without it the new window's own buffer size, taken as the display's. A buffer is drawn into only when its pointer,
  its stride and its size fit the frame; otherwise `qnx-cluster` exits 1, so nothing is written outside a buffer.
  `qnx-cluster` sets no window size, position or z-order (with `--scene gpu` a z-order alone); on the Pi 4 the test pattern has filled the display.
- **The pixel** is the renderer's `0xFFRRGGBB`. `--swap-rb` exchanges red and blue in every pixel of each frame before
  the post, for a buffer that wants them the other way round. The dumps are the renderer's own canvas, so `--swap-rb`
  never changes them.
- **`--pattern`** draws the test pattern each frame and takes no datagram: a white border at the four edges, a fortieth
  of the smaller side wide (`CL_APP_PATTERN_EDGE`), a white square at the top left, and red, green and blue bars from
  left to right. A window that fills the display shows the whole border; red and blue exchanged show the channel order
  the buffer wants, which `--swap-rb` puts right. It opens no socket and ignores SIGUSR1.
- **The cluster** (neither `--render-state` nor `--pattern`): one UDP socket bound to every address of the Pi at port
  7190. `poll()` waits for a datagram or the next frame, a frame each `CL_APP_PERIOD_MS` (40), in ms. Each pass reads at
  most `CL_APP_DRAIN_MAX` (64) datagrams, and none once SIGTERM or SIGINT has come, so a flood starves neither the frames
  nor the stop. Each datagram goes to `cl_feed_step` on CLOCK_MONOTONIC at its own receive, and each frame calls
  `cl_tick` and draws `cl_render` of the state at that time. `qnx-cluster: ready` is printed once the display is open
  and the socket bound (for `--pattern`, once the display is open).
- **SIGUSR1** only sets a flag. The loop then calls `cl_tick` and writes the dump of the state as it then is (a stale
  slot or NO DATA drawn as such, never old values redrawn as fresh) at the buffers' size to `--dump`'s PATH, and prints
  `qnx-cluster: dump written`. Without `--dump`, or when the dump cannot be written, it says so on stderr and draws on.
  SIGUSR1 is held off while the display is opened and while a frame or a dump is made, so that it never cuts a Screen
  call or the dump's write short; one that comes meanwhile is taken as soon as the hold ends.
- **SIGTERM or SIGINT** ends either mode with exit 0, the cluster after one line of counts, as `cluster-sim` prints it
  (`qnx-cluster: accepted N restarts N dropped length N ... order N`). The counts go to stdout only; the cluster draws
  no counter. SIGTERM and SIGINT are never held, so that a stop reaches a Screen call that waits: a frame or a dump it
  cuts short fails with its lines on stderr, and the run still ends as the stop does, with exit 0 (a stop that cuts the
  open short may make the open fail, exit 1). The first of them puts back both signals' default action, so should a
  Screen call not return even then, a second SIGTERM or SIGINT ends the process at once, by that signal's default action
  and with no counts line.
- `--size WxH` is taken from 320 x 120 to 16384 x 16384, the renderer's bounds. A refused command line, FILE or option
  exits 2, opens nothing and writes nothing, and no argument's value is printed. A display that cannot be opened or
  whose buffers are outside the renderer's bounds, a socket, clock or `poll()` that fails, a frame that cannot be drawn
  or posted while no stop has come, and a one-shot dump that cannot be written exit 1.

**The build** is the `Makefile`'s:

- `make cluster-sim` builds `cluster-sim` with gcc, `-std=c99 -Wall -Wextra -ffp-contract=off -O2`, linking `-lm`.
- `make qnx-cluster` builds `qnx-cluster` with `qcc -Vgcc_ntoaarch64le` and the same flags, with `cl_link.c`, linking
  `-lhyp -lscreen -lsocket -lm`, on the PC once the SDP's environment is sourced (`qnxsdp-env.bat` on Windows,
  `. qnxsdp-env.sh` on Linux); without it the target stops before any compiler runs. For the Pi 4 the environment is
  that SDP's own `qnxsdp-env.bat`, and `OUT` a folder outside every repository.
- Each writes to `OUT`, by default `$(HOME)/.cache/sdv-cluster`; on the PC, pass `OUT=DIR`, a directory outside every
  repository. An `OUT` inside the repository is refused before anything is made: by its text when make reads the
  `Makefile`, and in the shell before `mkdir`, even by `make -n`, by identity: the nearest directory of `OUT` that
  exists, resolved by `pwd -P`, and each of its parents are compared with the repository by `test -ef`. So an `OUT`
  that reaches the repository under another spelling (another letter case where the file system ignores case, as the
  PC's does, or a symbolic link) is refused too, and nothing is written into the tree. `qnx-cluster` is built with the
  SDP's compiler against libscreen and libhyp: it is QNX-derived and is never committed, and no CI job builds it.

### The link source

`--source feed|link` picks what is drawn. `--source feed`, the default, is the cluster above, unchanged. `--source link`
is the QNX host's thin client of the guest program: it reads the guest's QCS1 record and draws it with the unchanged
renderer, and owns no feed logic. Even so the host carries one application process, this client. It is drawn by v1 only,
and the Pi 4's card draws the feed (`--source feed`).

- **`--link shmem|udp`**, shmem by default. With shmem, `qnx_cluster.c` attaches the vdev-shmem region `cl-qcs1` by its
  name (`hyp_shm_create`, `hyp_shm_attach_ext`, `hyp_shm_data`, with `hyp_shm_size` for its size; `hyp_shm.h` is the
  SDP's, included at build time and never copied), and each frame reads it once (`cl_link_rx_shm`), with no poke; the
  shmem source opens no socket at all; for these calls `make qnx-cluster` links `-lhyp -lscreen -lsocket -lm`. A region
  smaller than `CL_LINK_SHM_BYTES` (80), or not 8-byte aligned, exits 1, as does one that cannot be attached. With
  udp, one UDP socket is bound to `--bind ADDR` at port 7192 (`CL_LINK_PORT`), and each pass reads at most
  `CL_APP_DRAIN_MAX` (64) datagrams (`cl_app_link_drain`), none once SIGTERM or SIGINT has come; a datagram whose
  source address is not `--peer ADDR` is dropped and counted as foreign before the link sees it, which is a filter,
  not authentication.
- **Each frame** calls `cl_link_rx_tick`, the link's stale bound, and draws `cl_render` of the link's state, the blink
  on the host's clock. A refused record is counted and never drawn; no accepted record for `CL_LINK_STALE_MS` (500) draws
  NO DATA, never the last values. SIGUSR1's dump is of that state after its own `cl_link_rx_tick`, and `qnx-cluster:
  ready` and `qnx-cluster: dump written` are the lines they are for the feed.
- **The counts line** at the end names `cl_link.h`'s codes 1..14 in order, then the foreign datagrams:
  `qnx-cluster: link accepted N restarts N refused length N ... seq N foreign N`.
- **The refusals**: `--bind` and `--peer` are IPv4 literals in loopback or RFC 1918, as `feed.py` takes them, required
  with `--link udp` and refused otherwise; `--link`, `--bind` and `--peer` are refused without `--source link`, and
  `--source link` with `--render-state` or `--pattern`. Each refusal exits 2, opens nothing and prints no value. On the
  Pi the addresses are given on the command line; none is in this tree.

[tests/test_sdv_cluster_host_link.py](../../tests/test_sdv_cluster_host_link.py) holds the link source: `cl_app.c`
behind the test's own display and platform (the region a POSIX shared-memory object, loopback and ephemeral ports),
with a writer process and datagrams standing in for the guest. On both forms a SIGUSR1 dump at each golden's record
equals that golden in the 1920 x 1080 manifest; the writer stopped or killed draws the no-data golden after
`CL_LINK_STALE_MS`, in the frames and the dump; refused records are counted and never drawn; a foreign source is
dropped and counted; a record left before the host started is not drawn; the drain is bounded and stops; the shmem
source opens no socket; every refusal exits 2. `qnx_cluster.c`'s region part is read as text only.

What these tests do not show: that a host process attaches to the region the guest makes under the QNX Hypervisor on
the Pi 4, the unit of the region's size, and the region's caching; any hyp_shm or Screen call, since none is executed
here; the guest's loop and the walk through both hops; any timing (the tests' sleeps are margins); and any safety
property.

### Its tests

[tests/test_sdv_cluster_qnx.py](../../tests/test_sdv_cluster_qnx.py) holds the back end and the Makefile.

- **The source**, read as text: `qnx_cluster.c` includes `screen/screen.h`, POSIX and the cluster's headers only, and
  `cl_app.c` POSIX and the cluster's headers only, neither any header of the safety monitor's; every Screen name
  `qnx_cluster.c` uses is one of the Screen names for the two routes (the window route posting with flags 0,
  the pixmap route with `SCREEN_WAIT_IDLE`) or one of the property accessors and handle types those are set and read
  by, and no other file calls Screen; a buffer is drawn into only when its pointer, stride and size fit; SIGUSR1 alone
  is held while the display is opened and a frame or a dump is made, and the first stop puts back both stop signals'
  default action; the drain loop checks the stop flag and is bounded; the C is integer only and reads CLOCK_MONOTONIC
  only; and the portable sources are the feed, renderer and feed step, by their sha256.
- **`cl_app.c` on Linux**, built with gcc (`-Werror -Wpedantic`, at `-O2` and under `-fsanitize=address,undefined`)
  behind a display written in the test, whose rows carry padding a frame must never write: `--render-state` against the
  goldens and the 1920 x 1080 manifest, every refusal, the pattern against a reference written in the test (and
  swapped by `--swap-rb`), the cluster over UDP on loopback on an ephemeral port (the first frame no data, frames to
  the goldens, the SIGUSR1 dump of a fresh state and after `STALE_MS` of silence, a burst of SIGUSR1 while frames are
  drawn, `--swap-rb` on the frames but never on the dump, every drop counted), the drain one pass at a time, the
  signals (the display checks in its open and each frame that SIGUSR1 is held and SIGTERM and SIGINT are not; a stop
  while a post waits ends either mode with exit 0, and SIGUSR1 never ends the wait; a post that never returns is ended
  by a second SIGTERM or SIGINT), and each exit 1.
- **The Makefile**, with make: `make -n qnx-cluster` names qcc with the flags and the libraries, `make cluster-sim`
  builds with no warning into `OUT` and draws a golden, an `OUT` inside the repository is refused by its text, and by
  identity through a symbolic link, in another letter case where the file system ignores case, and in the tree's own
  spelling when the `Makefile` is read through a link, with nothing made; an `OUT` outside it is taken through a link
  too, an empty `OUT` is refused, the default `OUT` is under `$HOME`, and without the SDP's environment the QNX target
  stops before any compiler.
- They need gcc and make on Linux and skip without them, or fail under `SDV_REQUIRE_GEN=1`.

What these tests do not show: that `qnx-cluster` builds (that is the qcc build on the PC, outside CI) or runs on QNX;
any Screen call, since none is executed here; that the CPU can write a window buffer under the Pi's display driver,
which route draws, what the display shows, which channel order it wants, and where the window sits; whether a signal
would interrupt a Screen call at all, or whether a Screen call returns once a stop has come (the tests' display stands
in for a post that waits and for one that never returns); the identity refusal under the SDP's make on the PC, which
these Linux tests do not run; any timing (the tests' sleeps are margins); and any safety property: the cluster judges
nothing.

## What is portable

`cl_feed.c` and the two headers are plain C99 with libm and nothing else: no socket, no clock read and no Screen call,
which belong to the back ends. They build with `-std=c99 -Wall -Wextra -ffp-contract=off` and link `-lm`, with gcc on
Linux here and, in the QNX back end, with qcc for QNX. `clfeed.py` is the reference the C is held to, and the encoder
the feeder uses. `cl_render.c`, with `cl_render.h`, `cl_glyphs.h` and `cl_sine.h`, is plain C99 with stdio and stdlib
and nothing else, in integer arithmetic only, with the same flags; it draws into memory the caller owns (the dump into
a canvas it allocates and frees itself) and writes only to a `FILE` the caller opened. `clsine.py` needs only the
standard library. `cl_step.c` and `cl_step.h` are plain C99 with `cl_feed.c` and nothing else, in integers only, with
the same flags: they read no clock (`now_ms` is the caller's) and call no socket or Screen function, so the QNX back
end takes them unchanged. `cluster_sim.c` is the Linux back end: POSIX only, with the socket, `poll()`, the signals
and the one clock read, CLOCK_MONOTONIC, that the portable files leave out. `cl_app.c` and `cl_app.h` are
`qnx-cluster`'s portable half, POSIX only in the same way and with the same flags: the command line, the one-shot
dump, the test pattern and the live loops of both sources, with no Screen or hyp_shm call, so the tests build and run
them on Linux. `cl_link.c` and `cl_link.h` are plain C99, integers only, with the compiler's `__atomic` builtins for
the shmem form's counter and nothing else: no socket, shared-memory, clock or Screen call, which are the back ends';
`cllink.py` needs only the standard library. `cl_guest.c` and `cl_guest.h` are `qnx-cluster-guest`'s portable half,
POSIX only in the same way and with the same flags: the command line, the feed socket, `poll()`, the signals and each
period's publish, with no shared-memory or Screen call, so the tests build and run them on Linux as well.
`qnx_cluster.c` is the one file here that is not portable on the host's side: it holds the QNX back end's Screen calls
and the attach of the link's region by `hyp_shm.h`'s calls and nothing else, and builds only with qcc against
libscreen and libhyp. `qnx_cl_guest.c` is its counterpart on the guest's side: it holds the shared-memory factory's
calls of `qvm/guest_shm.h`, the region's mapping and `main`, and nothing else, and builds only with qcc, by `guest.mk`.

The renderer includes `cl_state.h` and reads no datagram bytes. A periodic slot's value is drawn only while
`fresh[slot]` is 1; otherwise it is drawn as "--" in grey. The needle is drawn only while `fresh[CL_SLOT_V]` is 1 and
the mode is live, and is hidden otherwise, so it never shows a speed that was not received: a datagram over the
backstop leaves the mode live with `needle_kmh10` at 0. The hazard telltale follows `hazard` while
`present[CL_SLOT_HAZARD]` is 1 and the mode is live, and is "--" in grey otherwise. A telltale that is off is not drawn: UN R121, 5.3.5, lets it
give light only for its condition or in the bulb check. In mode `CL_MODE_NO_DATA` the cluster shows
NO DATA. Every value lies within its display range in `cl_state.h`.

### The modes and the supervisor

Two parts that do not draw. `cl_mode` decides what the cluster shows: which source the values come from, whether the
autopilot or a takeover request is up, and which card and chips. `cl-super` keeps the cluster's renderers running.
`qnx-cluster --renderer v2` draws by the first and, with `--heartbeat`, is watched by the second; the next section
says how.

| file | what it is |
|---|---|
| `cl_mode.h`, `cl_mode.c` | `cl_mode_step(mode, &in, now_ms)`, the mode after one step: a pure function in plain C99, integers only. Its inputs are the feed step's `cl_state` with the times since the last accepted and the last rejected datagram, a backup speed and gear, the QM feed's freshness and the network link's state. The header states every rule. |
| `clmode.py` | Its reference in Python, and the vector writer (`python3 -B clmode.py vectors OUT`, `check FILE`). Standard library only. |
| `cl_super.h`, `cl_super.c` | The supervisor: the life of one child (`cl_super_life`), with no system call in it, the command line (`cl_super_parse`) and the running loop (`cl_super_run`). C99 and POSIX, integers only. |
| `host/sdv-set.sh` | The Pi 4 host's loader, in its image as `/proc/boot/sdv-set.sh`: which set of programs `cl-super` runs. |
| `host/sdv-host.sh` | What a file on the Pi 4 host's card decides, in its image as `/proc/boot/sdv-host.sh`: the host's and the Orin's address, sshd, the guest. |
| `pi4-pins.json` | The sha256 of each program built with qcc for the Pi 4, the digest of the sources it was built from, and the names of the two sets. `tests/test_sdv_cluster_pins.py` is red once a source moves. |
| `cl_super_main.c` | `cl-super`'s `main`, with the design's values. `make cl-super` builds it into `OUT`, with gcc, or with the compiler `SUPER_CC` names. |

**The source.** The cluster starts in BOOT (the bulb check, no value) and goes on to NO DATA. It takes the vehicle
feed as PRIMARY, or the second source as BACKUP, only after that was fresh without a break for the hold. A source that
goes stale is left in that step, so a lost feed never stays on the screen as live, not even when one step comes late:
a silence between two steps counts as one, and a late step over a feed that never stopped changes nothing. The caller
tells the two apart with `longest_gap_ms`, which it keeps as `cl_mode.h` says; left at 0, a late step over 500 ms or
more shows NO DATA for a hold. The second source is read by `qnx-cluster` under v2; no QM feed or link state is read
yet, and their inputs stay 0.

**The drive state.** MANUAL, AUTO and the two takeover requests, under PRIMARY only, from the engagement and the takeover
level of the feed v2. AUTO is drawn from the last datagram alone: when that one lacks the engagement or the level, the
cluster is MANUAL at the next frame and names it in the CL-E03 chip. A takeover request is drawn on for `CL_STALE_MS` without them. A request also waits for no hold: a
fresh one ends NO DATA and the backup at once. The feed's speed and gear wait for `CL_MODE_HOLD_MS` all the same; until then the
backup's are drawn, when they have held as long, or none, and CL-E03 names them. The cluster
never guesses a level, and it never makes up a takeover request. The time left is drawn only while it came with
the level that is shown. Under the feed v1 it stays MANUAL. Each new red request has an alert, unless `--takeover-alert steady` switches it off (`cl_mode.h`, THE POLICY). `anim_q`
moves the layout and delays nothing.

**The errors.** One card at a time: CL-E04 over CL-E02 and CL-E01, which are chips while the backup's values are shown.
CL-E03 names the missing fields, and CL-E05 says the two sources disagree; the speed and gear are then the backup's. The
backup has no hazard: with the vehicle feed gone the hazard is not known, and `hazard` is 0.

**The supervisor.** `cl-super --child NAME [--heartbeat MS] -- PATH [ARG...] ';'`, once per child, up to eight. Quote the
`;` in a shell. A child given a heartbeat finds a pipe at descriptor 3 and writes a byte per frame; it has a grace until
its first byte, and no silence longer than its MS after it. A silent child is sent SIGTERM, then SIGKILL. Every child that
ends is reaped and started again after a back-off that grows; when its budget of starts is spent it stays down, one line
says so, and the others go on. With none left `cl-super` exits with 1. On SIGTERM it ends all its children and exits with
0. Each child has its own back-off and budget, and no descriptor but the standard three and its own pipe's end. The
design values are in `cl_super.h` and `cl_super.c`. There is no configuration file and no shell. On the Orin S-CORE's launch manager
can take its place ([sdv/score](../score/README.md)).

**The sign.** With `--sign FILE` before the first child, FILE is there as long as a child is given up, with one line for each that
says how it ended. It outlives `cl-super`, and one started later takes it away only once each of its children has run for
`window_ms` without an end. The loader gives `/tmp/sdv-set.down` for the display program, and `sdv-set.sh status` says what is in
it, so a second party on the host, or over SSH, can tell that the display was given up. The driver is shown nothing by it.

**The loader.** `host/sdv-set.sh boot` runs the set of programs marked for one try, else the one marked good, else the
image's own. The end of `cl-super` with 1 is what it goes by: a set that gives up makes way for the next one. The image's own
is the last, so it is never given up: `AGAIN_S` seconds after its `cl-super` ended, killed or spent, it is started again. It takes
the feed from the Orin alone (`--feed-ends`), also after a round that gave up. Only when the file with the addresses is not there, or
`sdv-host.sh ends` finds that they fail the host's rule, does the cluster take the feed from this host alone, where nobody sends one. It then
shows NO DATA, and the console and its log say so: that is better than a dark panel, and better than a speed from an unknown sender.
The file is looked at before each round. After a round that gave up, the cluster is told its one sender and no address to bind to (`--feed-peer` alone),
until the next boot: a host address that the interface does not have, or a loopback that cannot be bound to, then costs that round and no picture. A set on the card whose options name no sender (`--feed-ends` or `--feed-peer`; `--ends` or
`--peer` of the gateway) is refused, also one that was marked good before.
A stop on request (exit 0) ends the loader too, and `sdv-set.sh stop` one that is in its pause. One loader runs at a time, and
a cluster that hangs after its `cl-super` was killed is ended before the next one starts. `host/sdv-host.sh` takes `net.conf`
only when both its addresses are in loopback or RFC 1918, the cluster's own rule, and else the image's default. [tests/test_sdv_cluster_loader.py](../../tests/test_sdv_cluster_loader.py) runs it with
stand-ins for the host's tools; it does not show QNX's shell or the board.

[tests/test_sdv_cluster_mode.py](../../tests/test_sdv_cluster_mode.py) holds every row of the transition table to demands
written by hand, the C to the reference on the vectors
([tests/fixtures/cluster/mode-vectors.txt](../../tests/fixtures/cluster/mode-vectors.txt)) and on random sequences, and
the properties: no stale value as live, no source kept over a silence, a late step ending where many small ones do, one
card at a time.
[tests/test_sdv_cluster_super.py](../../tests/test_sdv_cluster_super.py) holds a child's life on a stepped clock, and the
running supervisor on real children that exit, crash, hang, never beat, flood their pipe, ignore SIGTERM or close their
pipe. What these tests do not show: either part built by qcc or run on a QNX host, what the display
shows while a child is down, any timing, and any safety property: the cluster judges nothing. When `cl-super` is itself
killed, Linux kills its children with it, at whatever point that is; on QNX they go on until the loader ends them.

### The cluster's program under v2

`qnx-cluster --renderer v2` is the parts above in one program. `cl_app.c` owns the sockets, the clock and the loop;
`cl_show.c` (with `cl_show.h`) takes the feed step's state and the backup's, steps `cl_mode` once a frame on the
frame's own clock reading, and makes the view the renderer draws. It decides nothing that `cl_mode` has decided. v1
stays the default and the fallback, its frames, dumps and lines unchanged.

- **What is shown.** The bulb check at the start (BOOT: telltales, no value), then NO DATA with the CL-E01 or CL-E02
  card, the primary source in the manual or the autopilot's layout with its two takeover requests, or the backup
  source: the speed and the gear alone, each with its BACKUP tag. A value is drawn only while its slot is fresh, and
  from the backup only while the backup's is; everything else is an em dash. A missing field the mode names has an
  amber mark beside its em dash. A hazard that is not known is an em dash in the telltales' row, not a dark triangle.
  In reverse the word REVERSE stands where no drive tag does, and the path and the navigation card are away. A card
  covers no live value: under a live source the same error is a chip, one at a time, in the order CL-E01, CL-E05,
  CL-E02, CL-E03.
- **The backup source** comes on port 7193 (`cl_backup.h`), on a socket and with a bounded drain of its own, so that a
  flood on one port starves neither the other nor the frames. Without that socket one line says so and the cluster
  runs on; a receive that fails closes it, and its values go stale by themselves.
- **A frame, a post or a dump that blocks for 500 ms or more** is followed by NO DATA for a hold, though the feeds never
  stopped: the datagrams that waited carry the time of their read, so their age is not known. Leave at least 2 s between
  two dumps.
- **The lines.** A change of source or card prints `qnx-cluster: shows BOOT|NO-DATA|PRIMARY|BACKUP card none|E01|E02`,
  with no time and no count. The counts line at the end goes on with the v2 datagrams' and the backup's drops.
- **`--level 0|1|2`** (2 by default) is the detail level. **`--clock`** draws the host's local time; without it the
  clock is an em dash, since only who set the host's time may say that it is right, and a date before 2026 stays an em
  dash with it. Both are v2's only.
- **`--scene cpu|gpu|none`** (cpu by default) says who draws the street scene. `cpu` is this renderer, as without the
  option. `gpu` leaves the middle of the picture transparent over the window of `qnx-cluster-scene`
  ([scene/README.md](scene/README.md)) for as long as that program's frame count moves, and shows this renderer's own road
  otherwise (`cl_layer.h` has the rule); beside the open middle the road has no lines, as they would not meet the street's;
  the line `qnx-cluster: scene open|covered` says when it changes. The street is open only while its
  speed is the one shown (`cl_match_step`). `none` is
  `--level 0`. `gpu` and `none` need `--renderer v2`.
- **`--takeover-alert afresh|steady`** (afresh by default under `--renderer v2`): the red edges of takeover
  request 2 flash for 3 s, a dark quarter second after each lit one, from the step of each new request. With `steady` a second
  request changes nothing on a display that still shows the first. The option needs `--renderer v2`; v1 has no such edges.
- **`--render-state FILE`** takes a datagram of either feed as just accepted, steps the mode with it until the bulb
  check and the layout's animation are over, and draws that view whole. **SIGUSR1**'s dump is the view at that moment,
  drawn whole at `t_ms` 0.
- **`--heartbeat`** writes one byte to descriptor 3 (`CL_SUPER_HEARTBEAT_FD`) after each frame that was posted, with
  either renderer, and from nowhere else: the byte says that a frame reached Screen. Before anything is opened the
  descriptor must be a pipe open for writing, else exit 2. A full pipe drops the byte, and a pipe whose reader is gone
  ends the beats with one line, not the drawing.
- **`cluster-pc`** (`cluster_pc.c`, `make cluster-pc` with gcc) is the same program behind a display in memory, on
  loopback: `cluster-pc DIR EVERY MAX [qnx-cluster's arguments]` writes every EVERYth posted frame into DIR, at most
  MAX of them. With `feed.py play day3-play.jsonl --feed v2` it walks the layouts and both takeover requests on a PC.

On the Pi 4 the host starts it as `cl-super --child cluster --heartbeat 1000 -- PROGRAM OPTIONS ';'`. PROGRAM and OPTIONS
come from a set on the card, whose options are the files in `pi4/` (`udp/args`, or `score/args` with the gateway's
`score/gw.args`): `--renderer v2 --heartbeat --size 1920x1080` and the feed's ends, below. Without a set the host starts
the image's own program with the same options. The fallback is `--renderer v1`. Whatever stops the cluster
stops `cl-super` first, which would start it again. A large dump stops the beats while it is written, so a dump and
the budget check are run without `cl-super`.

**What the heartbeat does not cover.** A process that hangs is ended by `cl-super` and started again in BOOT, with no
mode, value or trail of the one before. Until it is dead its last posted frame, old values included, may stay on the
display: for the silence, the wait after SIGTERM and the start. Nothing in the process can prevent that. A heartbeat
of NO DATA frames is a healthy one: it says nothing of the feeds.

**CL-E04, the link.** `--feed-link NAME` (v2 only) names the interface the cable is in, and `cl_net.c` reads its link state
every `CL_NET_PERIOD_MS` (200). Once no source is live, a link that is down is the CL-E04 card, "Network link down", and a feed
that is silent over a link that is up is CL-E01, as it is without the option. The interface is named because the feeds' address
does not lead to it: on the Pi 4's host that is the bridge's, which stays up with the guest's device in it. The state is this
end's alone: a cable pulled at another board on the switch is a silent feed here. A name that was never there, or a driver that
gives no link state, blames no link. No scene feed is read.

[tests/test_sdv_cluster_show.py](../../tests/test_sdv_cluster_show.py) reaches each state by datagrams from the start,
with the view's fields written by hand beside each golden (`tests/fixtures/cluster/show/manifest-1920x1080.sha256`,
rewritten by `python3 -B tests/test_sdv_cluster_show.py regold`), steps over each edge in time, and runs the program
behind a display of its own, also under `cl-super`. What these tests do not show: the program built by qcc or run on
QNX, that QNX reports the descriptor `cl-super` hands over as a pipe, what Screen shows between two processes, the
Orin's own senders, any timing, and any safety property.

### The feed's ends

By default the feed's socket and the backup source's are bound to every address and take a datagram from any sender, so
one with a sequence far ahead takes the picture over. `--feed-peer ADDR` drops a datagram whose source address is not
`ADDR` before the step or the backup source sees it; `--feed-bind ADDR` binds both sockets to `ADDR` alone. Each is
optional and nothing changes without it. One address does for both sockets: both senders are the Orin's. With `--feed-peer`
a last line says `qnx-cluster: foreign feed N backup N`. `qnx-cluster-guest` takes the two options for its feed socket.
They go with `--source feed` and `--source score`; under the latter only the backup source has a socket here, and the
feed's port is `cl-gw in`'s, whose own `--peer` ([sdv/score](../score/README.md)) does the same for it.

**On the Pi 4 a start line names a file and no address.** The host writes `/tmp/sdv-net` at its start, before the cluster:
`HOST_ADDR=` its own address and `PEER_ADDR=` the Orin's, a line each. `--feed-ends /tmp/sdv-net` is `--feed-bind` and
`--feed-peer` from that file, and `--ends` the same for `cl-gw in` and `qnx-cluster-scene` (`../score/cl_ends.h`). Every set's
options in `pi4/` name it. A file that does not give both addresses is refused: the program ends with 2 and one line, and
the host goes on to its next set, with a line of its own. The image's own program is then started with this host as its only sender, where nobody
sends, and shows NO DATA ("The loader", above).

It is a filter, not authentication: a sender on the same network can write the peer's address as its own.
`tests/test_sdv_cluster_peer.py` runs both programs beside a foreign sender on loopback, with and without the options. It
does not show the QNX build or the boards' network.

### The sign to the Orin: cl-sign

`cl-sign --ends /tmp/sdv-net` says once a second to the Orin that this board runs, and whether its cluster has posted a picture
since the time before: eight bytes over UDP, `QCH1` ([cl_sign.h](cl_sign.h), [cl_sign.cpp](cl_sign.cpp)). The Display tells a stopped cluster from a board that
is gone by it ([sdv/cpp/display](../cpp/display/README.md), `--pi4`). It is a process of its own, so it goes on when the cluster or
its supervisor has ended.

It opens no way in: it only sends, to the one address in the host's file, and reads nothing from its socket. It learns of the
pictures from a count in shared memory that `qnx-cluster` keeps with `--heartbeat`, and trusts the count for nothing but that it
moves. A cluster that shows NO DATA posts pictures, so the sign says nothing about its values, and nothing about what the panel
shows. Built by `make cl-sign`; no start line on the host runs it yet. `tests/test_sdv_cluster_sign.py` runs both ends on a PC.

### The source score

`qnx-cluster --source score --score-lib FILE --score-config FILE` is the cluster with its feed taken over S-CORE inside
the host: `cl-gw in` ([sdv/score](../score/README.md)) has the feed's port 7190 and publishes each datagram, and the
cluster reads the instance `sdv/cluster/pi4` through `libcl_score.so`. The port is not opened. Everything after the read
is the feed's: both renderers, the modes, the backup source on its own socket, `--heartbeat`, `--clock` and `--dump`.
`--source feed` stays the default and the fallback.

- **The library** is opened by `../score/cl_load.c` once the display is open, and only with this source: nothing of
  S-CORE is linked, so the same binary runs where S-CORE does not. A library, a configuration or an instance that cannot
  be used is one line and exit 1, also where S-CORE raises SIGABRT. So is a start that hangs for `CL_APP_SCORE_START_S`
  (2 s), the first look for the gateway included; SIGABRT has its line until then too. `cl-super` starts the program again until its budget
  is spent and then ends with 1, and whoever started it can go on with `--source feed`. S-CORE's own log lines may stand
  beside that line.
- **Each pass** takes until nothing waits, at most `CL_APP_DRAIN_MAX` (64) datagrams, and none once SIGTERM or SIGINT has
  come. The reader has no descriptor for `poll()`, so the loop looks when it wakes for a frame. The clock is read before
  each take and is that datagram's time. A block of 500 ms or more therefore never shows an old value as live: what waited
  is late for the reader, or stale for the feed step, and v2 holds NO DATA as it does for the feed.
- **A take that fails** is counted, the first one is a line on stderr, and the next pass tries again. A provider that is there and
  refuses the reader is such a take. The values go stale by the feed's own rule meanwhile, and the program runs on: v2 still has its
  backup source, which comes straight from the network. A configuration whose numbers are not the library's is refused at the start.
- **The counts line** goes on with the reader's: `qnx-cluster: accepted N ... order N late N bad N errors N`.
- **The refusals**: both `--score` options are needed with `--source score` and refused without it; `--render-state`,
  `--pattern`, `--link` and `--budget-check` are refused with it. Each exits 2.

On the Pi 4 the gateway runs under a `cl-super` of its own, not beside the cluster under one: `cl-super` ends only when
all its children are down, so the fallback would wait for the gateway too.

[tests/test_sdv_cluster_score.py](../../tests/test_sdv_cluster_score.py) runs the program on Linux behind the fake
display, with a stand-in library for the errors and the clock, and with S-CORE's own library behind `cl-gw in`: the dumps
by both sources against the goldens, the gateway killed and started again, and the program stopped past the stale bound.
What these tests do not show: Screen and S-CORE's threads in one process on QNX, any timing, and any safety property.

## Tests

[tests/test_sdv_cluster_feed.py](../../tests/test_sdv_cluster_feed.py) holds the feed both ways;
[tests/test_sdv_cluster_feed2.py](../../tests/test_sdv_cluster_feed2.py) holds the feed v2 (the layout, the drop rules,
the step, the feeder and `day3-play.jsonl`), with its vectors in
[tests/fixtures/cluster/qcf2-vectors.txt](../../tests/fixtures/cluster/qcf2-vectors.txt); the link's record and
rules are held by [tests/test_sdv_cluster_link.py](../../tests/test_sdv_cluster_link.py) (its section above), and
`qnx-cluster --source link` by [tests/test_sdv_cluster_host_link.py](../../tests/test_sdv_cluster_host_link.py) (the
QNX back end's section). The guest and the host together, `feed.py play` through `cl_guest_main` to
`cl_app_main --source link` on both link forms, and the text the two share (the region's name and size, the period,
the ports, the record and the pass strings) are held by
[tests/test_sdv_cluster_play.py](../../tests/test_sdv_cluster_play.py), on Linux behind a platform the test writes,
not under the QNX Hypervisor.

- The Python half needs only the standard library. It holds the layout, the encoder, each drop rule and its order,
  the backstop and the conversions against hand cases and against a reference written in the test with fractions.
- The vectors, [tests/fixtures/cluster/feed-v1-vectors.txt](../../tests/fixtures/cluster/feed-v1-vectors.txt), are
  written by `clfeed.py` and committed. The test fails when they are stale; they are rewritten with
  `python3 -B sdv/cluster/clfeed.py vectors tests/fixtures/cluster/feed-v1-vectors.txt`. They hold good datagrams,
  one of each malformed kind, the order cases, the backstop's bound, the ties of each conversion, the display ranges'
  edges, and the edge vectors of each f32 input: FLT_MAX, -FLT_MAX, the smallest subnormal and its negative, plus and
  minus `IN_ABS_MAX`, and the next binary32 beyond each.
- The C half builds `cl_feed.c` with a driver written in the test, by gcc with the flags above plus `-Werror
  -Wpedantic`, at `-O0` and at `-O2`, into pytest's temporary directory, and holds its output to `clfeed.result_line`
  on every vector and on a seeded corpus. It also holds the headers' constants to `clfeed.py`'s and `cl_state`'s
  fields to their names and types. It needs gcc on Linux (WSL or CI's tooling job) and skips without it, or fails
  under `SDV_REQUIRE_GEN=1`.

## The feeder

The feeder sends the feed to the cluster from a state file or from the databroker. On the Orin it runs
on L4T as a plain host process, outside the SDV stack: `stack.py` neither starts nor knows it.

| file | what it is |
|---|---|
| `feed.py` | The feeder: `feed.py play FILE` sends a file's states in turn, each once per 100 ms tick for its hold (JSON lines, or a silent stretch), with no stack; `feed.py broker` sends what the databroker on its own host serves. Its UDP socket is bound to `--bind` and then connected to `--to` and port 7190 before the first read, so no listener snapshot lists it; a refused send is counted and the feeder goes on. `--to` may be given up to four times: each receiver gets the same bytes from a socket of its own, no send waits, and one that is absent or refuses holds back no other. The addresses are IPv4 literals in loopback or RFC 1918, and no argument's value is printed, not even in argparse's own refusals; no option is taken by an abbreviation. A `play` file is refused whole before anything is sent when any line is wrong (a hold over an hour and a slot named with null among them), and each hold is counted, never expanded. `play` needs the standard library and `clfeed.py`; `broker` also needs grpcio and kuksa-client 0.6.0. |
| `deployset.py` | The deploy set for the Orin, beside the stack's bundle and not in it: `write` and `check` keep `wheelhouse.txt` and `feeder-deploy.sha256` current with the two aarch64 locks and the files here; `verify DIR` checks a laid-out set against its manifest and refuses a missing, an extra or an altered file, a symbolic link or anything else that is no regular file, and a manifest that does not name exactly the set (the feeder's files, and each wheel of the set's `wheelhouse.txt` by its sha256, each once). The manifest in the set is anchored by this directory's copy, which the deployed commit's `deploy.sha256` covers and the deployment check compares byte for byte. Standard library only. |
| `feeder-start.sh` | The start line: `feed.py broker` from the deploy set, in the feeder's own venv (`FEED_VENV`), under `taskset -c` on `SDV_CONTAINER_CPUSET`, the stack's own cpuset, which it refuses as the stack does (core 0, 1, 2 or 4 among its rules). The addresses come in as `FEED_BIND` and `FEED_TO`, and `FEED_TO2`, off by default, is a second receiver's: the Pi's Linux guest, whose [vehicle view](../apps/vehicle-view/README.md) listens for the same feed. |
| `wheelhouse.txt` | The wheelhouse list: the 25 wheels of `sdv/stack/recorder/requirements.aarch64.lock` (the feeder's venv) and `sdv/sim/requirements.aarch64.lock` (the stack's host venv), each by name, version, file and sha256, a wheel both locks name once. No wheel is fetched here. |
| `feeder-deploy.sha256` | The deploy set's manifest, in `sha256sum -c` form: `feed.py`, `clfeed.py`, `deployset.py`, `feeder-start.sh`, `wheelhouse.txt` and each wheel under `wheels/`. |

- **The read.** Each tick of `broker` makes one kuksa.val.v2 `GetValues` of the six paths, in slot order, with a deadline
  of `READ_DEADLINE_MS` (50). A slot is present only from a data point with a value in that tick's read, the hazard
  included; the value goes as the databroker serves it, with no unit change. The hazard is `IsSignaling`'s current
  value, which v2 serves.
- **A failed read sends nothing.** An error status, the deadline passed or no connection: that tick sends no datagram,
  and the feeder keeps no value from one tick to the next. With the databroker gone, the cluster gets nothing and shows
  NO DATA.
- **The reconnect rule.** A failed read closes its channel, and the next tick opens a new one with
  `("grpc.use_local_subchannel_pool", 1)`, so no reconnect backoff carries over and a feeder started before the
  databroker sends in the first tick after it serves. A read that ran into its deadline on a channel that has never answered
  keeps it until the channel is a second old (`OPENING_NS`): with TLS a connection may take longer to open than a read may last.
- **The age bound.** A periodic slot goes absent once its value is more than `FEED_AGE_MAX_MS` (500) old, and the hazard
  once its value is more than `SLOW_AGE_MAX_MS` (5000) old: the lamp's provider writes it again every second, so its stamp is
  that provider's last sign of life. Neither version of the feed has a field for the hazard's age, so the feeder judges it. The age is taken against the databroker's stamp once, when the feeder first reads that stamp, and then grows with the
  monotonic clock, so a wall clock that is set makes no old value young; a stamp ahead of the clock at that first read has no
  age, and its slot stays absent until the next stamp. The drive state's two values have a bound of their own, `DRIVE_AGE_MAX_MS` (300). The age field is the oldest present periodic value's, so the receiver's
  backstop never fires while the feeder keeps its bound. `play` sends the ages its file gives.
- **One feeder at a time.** `feeder-start.sh` takes the lock `$HOME/.sdv-feeder.lock` and holds it while `feed.py` runs;
  [score-start.sh](../score/README.md), the same feed over S-CORE, takes the same one, so the second of the two is refused.
  `feed.py` started by hand takes no lock.

[tests/test_sdv_cluster_feeder.py](../../tests/test_sdv_cluster_feeder.py) holds the feeder and its deploy set.

- The tick, the age bound with a stepped clock and a held value, "databroker gone, feeder alive", a data point with no
  value, the read's channel rule with stand-in gRPC modules, `play`, the tick loop, the command line, the deploy set's
  list and manifest against the locks and the files, and the start line's refusals. The socket and start-line tests
  need Linux.
- Over real gRPC, with a stub databroker on loopback: the feeder started before the stub sends its first datagram in
  the first tick after the stub serves; nothing while the stub is gone or answers `NOT_FOUND`; a data point with no
  value makes its slot absent; `broker` ends on SIGTERM. These need a Python with grpcio and kuksa-client at the
  recorder lock's pins (`SDV_FEED_GRPC_PYTHON`, or `~/sdv-cache/probe-venv` in WSL) and skip without one, or fail
  under `SDV_REQUIRE_FEED_GRPC=1`.

What the feeder's tests do not show: the feeder on the Orin or against the stack's own databroker (the stub serves
`GetValues`); any timing; the wheels themselves (none is fetched or installed here); the receiver, the renderer and
the QNX build.

## What this does not demonstrate

- **The feeder on a host, the feed step and the QNX build.** `feed.py` reads a databroker and opens a UDP socket, but
  here only against a stub on loopback: these tests do not show it on the Orin, against the stack's own databroker, or
  with the real wheels. The step is driven by a caller's clock in tests and by CLOCK_MONOTONIC only in `cluster-sim` on
  Linux; these tests run nothing on QNX.
- **That a display shows these pixels.** The renderer draws into memory; which channel order the board's buffer
  wants, and what the screen shows, are not checked here.
- **Every size.** Any canvas from 320 x 120 up to 16384 on a side is drawn, but that every whole speed and set speed
  has digits of its own is checked at 320 x 120, 321 x 121 and 400 x 150 only, and the goldens at two sizes.
- **aarch64.** The tests here build and run the C on x86_64 only, where an unclamped out-of-range conversion gives LONG_MIN; on
  aarch64 it may saturate instead. Nothing in this tree shows that the qcc build draws as `cluster-sim` does at the edges.
- **The link on the Pi 4.** The QCS1 link runs here between processes on Linux only: the tests do not show the region
  under the QNX Hypervisor, the unit of its size or its caching, and the udp form has not run on the Pi 4. The link's
  checks are input validation, not integrity protection, and its source check is a filter, not authentication. The
  host's thin client is still an application process in the hypervisor's host domain, which widens what the host
  carries.
- **Any timing.** Nothing here measures anything, and the feed carries no system figure.
- **That the values are a vehicle's.** They are simulated, and pass through the SDV stack.
- **Any safety property.** The cluster judges nothing; its telltales carry no integrity claim, and the monitor is not
  in its path. Nothing here is certified.
