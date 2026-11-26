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
| `day2-play.jsonl` | The play walk: a state file sent through `feed.py play` on the Orin (`play` in the project's local design notes, not in this tree), one JSON line per state. A lead-in that no dump is taken of and that draws no golden, then one state for each of seven goldens of `tests/fixtures/cluster/render/manifest-1920x1080.sha256` in turn (parked-n, moving-d, reversing-r, stale-steer, hazard-lit, set-speed, frozen), each right after a `# golden: <name>` line naming the golden its dump in the middle of its hold must equal. No time in a neighbouring hold draws a hold's golden, the next hold's first `CL_STALE_MS` included, so a dump that slips reads as a difference. hazard-dark is not in the walk (a dump is at the blink's lit phase); no-data is not either, though a `silent` line would reach it. Each hold is a design value, at least `MIN_HOLD_MS` (20000) of tests/test_sdv_cluster_play.py, which drives the file through `cl_feed_step` to each golden; every value is simulated. |
| `cl_feed.h`, `cl_feed.c` | The feed in C: `cl_feed_decode(buf, len, &feed)` returns `CL_FEED_OK` or the first drop rule broken (`CL_DROP_*`), and leaves `feed` as it was on a drop; `cl_state_from_feed(&feed, &vals)` writes the display state. Plain C99 with libm. |
| `cl_state.h` | `cl_state`, the display state the decoder, the feed step and the renderer share; its fields are fixed by the specification, and their names and types are an interface. |
| `cl_render.h`, `cl_render.c` | The renderer: `cl_render(canvas, state, t_ms)` draws a `cl_state` into a `cl_canvas` the caller owns; the dump (`cl_render_dump`, `cl_dump_ppm`), the PPM writer `cl_ppm_write` and `cl_canvas_swap_rb`. Plain C99 with stdio and stdlib, integer arithmetic only. |
| `cl_glyphs.h` | The letters the cluster writes (P R N D, km/h, NO DATA, SIM), each 7 rows of 5 cells, drawn for this project cell by cell in the source. Included by `cl_render.c` only. |
| `cl_sine.h`, `clsine.py` | The renderer's quarter-wave sine table and the script that writes it: `python3 -B sdv/cluster/clsine.py write sdv/cluster/cl_sine.h`, and `check FILE` to compare. `cl_sine.h` is included by `cl_render.c` only. |
| `cl_step.h`, `cl_step.c` | The feed step: `cl_feed_step(&ctx, now_ms, buf, len)` takes one datagram and `cl_tick(&ctx, now_ms)` none, each on the caller's clock, and both write the `cl_state` in `ctx` (the order rule, each slot's freshness, NO DATA and the needle), with the drop counters beside it. Plain C99, integers only; no clock read. |
| `cluster_sim.c` | `cluster-sim`, the Linux back end: `--render-state FILE --dump PATH [--size WxH]` dumps one datagram's state as a PPM, and `--listen` takes UDP on loopback through `cl_feed_step`, with PPM frames and a dump, for a live check on the PC. POSIX only. |
| `cl_app.h`, `cl_app.c` | `qnx-cluster`'s portable half: `cl_app_main(argc, argv, &platform)` takes the command line and runs the one-shot dump, the test pattern (`cl_app_pattern`) or the cluster's live loop (the socket, `poll()`, the clock, the signals and the dump's write, each pass of reads bounded by `cl_app_drain`), behind a display the back end opens. POSIX only. |
| `qnx_cluster.c` | `qnx-cluster`, the QNX back end: the Screen calls of both routes (`--route window` and `--route pixmap`) and nothing else; its `main` hands `cl_app_main` the display, every address at port 7190 and the frame period. Built only by qcc. |
| `Makefile` | `make cluster-sim` (gcc) and `make qnx-cluster` (qcc, once the SDP's environment is sourced), each into `OUT`, a directory outside the tree. |

## The feed (v1)

One datagram per feeder tick, UDP over IPv4 to port 7190, exactly 48 bytes, little-endian, every f32 IEEE binary32.

| bytes | field |
|---|---|
| 0..3 | magic, ASCII `QCF1` |
| 4 | version, 1 |
| 5 | flags, each "a value is present": b0 v, b1 a_x, b2 steer, b3 gear, b4 hazard, b5 ctl_v; b6 and b7 zero |
| 6..7 | u16 age in ms of the oldest present periodic value (v, a_x, steer, gear, ctl_v), saturated at 0xFFFF; 0 when none is present; the hazard never enters it |
| 8..15 | u64 seq, from 1 at each feeder start |
| 16..23 | u64 the feeder's CLOCK_MONOTONIC in ns, for logs, never compared with the Pi's clock |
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

## The display units

Each present f32 input is clamped to [-`IN_ABS_MAX`, `IN_ABS_MAX`] (1000, exact in binary32), multiplied once in
binary32, rounded once by `lrintf` in the default round-to-nearest-even mode, and clamped to its display range:

| `cl_state` field | from (`clamp`: to +-`CL_IN_ABS_MAX`) | display range |
|---|---|---|
| `speed_kmh10` | lrintf(fabsf(clamp(v)) * 36.0f), tenths of km/h | 0..`CL_SPEED_KMH10_MAX` (3000) |
| `ctl_kmh10` | lrintf(fabsf(clamp(ctl_v)) * 36.0f), tenths of km/h | 0..`CL_CTL_KMH10_MAX` (3000) |
| `ax_cms2` | lrintf(clamp(a_x) * 100.0f), cm/s^2 | +-`CL_AX_CMS2_ABS_MAX` (2000) |
| `steer_d10` | lrintf(clamp(steer) * 10.0f), tenths of a degree | +-`CL_STEER_D10_ABS_MAX` (900) |

The clamp keeps every product finite and far inside a C long, where `lrintf`'s result would otherwise be unspecified.
The speed's digits are `(speed_kmh10 + 5) / 10` in integer arithmetic. `cl_state_from_feed` gives the state of a
datagram as just accepted: each present slot fresh, the needle settled at the speed, the mode live, an absent slot's
value 0. `clfeed.py` computes the same in binary64, where the product of two binary32 values is exact, rounded once to
binary32 and then half to even.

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
| the speed, `(speed_kmh10 + 5) / 10` km/h, with km/h under it | `speed_kmh10` | `fresh[CL_SLOT_V]` and live | "--" in grey |
| the needle, on a dial of 0..300 km/h over 240 degrees | `needle_kmh10` | `fresh[CL_SLOT_V]` and live | hidden |
| the gear: P R N D with one lit, N for 0, D for a forward gear, R for a reverse gear; P is never lit, since the gear has no park value | `gear` | `fresh[CL_SLOT_GEAR]` and live | "--" in grey |
| the steering bar from its zero mark, positive (left) to the left | `steer_d10` | `fresh[CL_SLOT_STEER]` and live | "--" in grey |
| the acceleration bar from its zero mark, positive (forward) upward | `ax_cms2` | `fresh[CL_SLOT_AX]` and live | "--" in grey |
| the set speed: a marker on the dial and a readout beside its icon, `(ctl_kmh10 + 5) / 10` km/h as the speed's | `ctl_kmh10` | `fresh[CL_SLOT_CTL_V]` and live | the readout "--" in grey, the marker hidden |
| the hazard telltale: lit or dark by the blink while `hazard` is 1, dark while it is 0 | `hazard` | `present[CL_SLOT_HAZARD]` and live | grey |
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

## The feed step and cluster-sim

The feed step turns the stream of datagrams into the `cl_state` the renderer draws. `cl_feed_step(&ctx, now_ms, buf,
len)` takes one datagram and `cl_tick(&ctx, now_ms)` none; each first brings the state to `now_ms`, which is the
caller's clock in ms (the back ends hand it CLOCK_MONOTONIC), so a test steps it and the step itself reads no clock. A
call with an earlier `now_ms` than one before is taken at the latest seen. `cl_step_init` sets up a `cl_step`, and a
zeroed one is the same.

- **The decode and the drop counters.** Each datagram goes through `cl_feed_decode`; a drop is counted in
  `ctx.drops[CL_DROP_*]` under the first rule it breaks and changes nothing else. A dropped datagram is no datagram:
  it keeps no slot fresh and holds off no NO DATA. `ctx.accepted` counts the accepted ones.
- **The order rule.** A seq not above the last accepted one is dropped and counted under `CL_DROP_ORDER`, the number
  after `cl_feed.h`'s rules, unless `RESTART_MS` (1000) or more passed since the last accepted datagram: that is a
  feeder restart, accepted and counted in `ctx.restarts`.
- **`STALE_MS` (500), per slot.** An accepted datagram, after the receiver's backstop, refreshes each slot present in
  it. A periodic slot stays fresh, with its last value, until `STALE_MS` after it was last refreshed, whether or not
  the last datagram carried it; then it is not fresh, its value is 0, and the renderer draws "--". With no datagram
  accepted for `STALE_MS`, or none yet, the state is the zeroed `cl_state`: NO DATA, the needle hidden.
- **The hazard's own rule.** The hazard follows the last accepted datagram with no age bound: present, with its byte,
  while that datagram carried it, and grey as soon as one comes without it or under NO DATA.
- **The needle.** While the speed is fresh and the mode live, `needle_kmh10` eases toward `speed_kmh10`: each ms by a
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

`qnx-cluster` draws the cluster on the Raspberry Pi with QNX's Screen, from the feed on port 7190. It is two files of
its own: `qnx_cluster.c` holds the Screen calls and nothing else, and `cl_app.c` (with `cl_app.h`) holds the rest of the
program in POSIX, so the tests run that part on Linux behind a display of their own. The decode, the feed step and the
renderer are `cl_feed.c`, `cl_step.c` and `cl_render.c`, unchanged.

- **`--render-state FILE --dump PATH [--size WxH]`**: one shot, as `cluster-sim`'s. FILE must be one 48-byte datagram,
  taken as just accepted (a datagram the decode drops is refused), and the dump of its state, with the needle settled
  and the blink lit, is written to PATH as a PPM. No display, socket, signal or clock is touched. The size defaults to
  1920 x 1080.
- **The routes**, `--route window|pixmap` (window by default), are the two ways of software drawing into Screen's own
  buffers: `SCREEN_FORMAT_RGBX8888`, `SCREEN_USAGE_WRITE | SCREEN_USAGE_NATIVE`, two window buffers. The window route
  draws each frame into the window's free render buffer and posts it. The pixmap route draws into a pixmap's buffer,
  blits the whole of it into the window's render buffer and posts with `SCREEN_WAIT_IDLE`, which returns once the
  display shows the post, so the blit has read the pixmap before the next frame writes it. The buffers are `--size`, or
  without it the new window's own buffer size, taken as the display's. A buffer is drawn into only when its pointer,
  its stride and its size fit the frame; otherwise `qnx-cluster` exits 1, so nothing is written outside a buffer.
  `qnx-cluster` sets no window size, position or z-order: where the window sits beside the launcher, and whether it
  fills the display, remains unverified.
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
- `make qnx-cluster` builds `qnx-cluster` with `qcc -Vgcc_ntoaarch64le` and the same flags, linking `-lscreen -lsocket
  -lm`, on the PC once the SDP's environment is sourced (`qnxsdp-env.bat` on Windows, `. qnxsdp-env.sh` on Linux);
  without it the target stops before any compiler runs.
- Each writes to `OUT`, by default `$(HOME)/.cache/sdv-cluster`; on the PC, pass `OUT=DIR`, a directory outside every
  repository. An `OUT` inside the repository is refused before anything is made: by its text when make reads the
  `Makefile`, and in the shell before `mkdir`, even by `make -n`, by identity: the nearest directory of `OUT` that
  exists, resolved by `pwd -P`, and each of its parents are compared with the repository by `test -ef`. So an `OUT`
  that reaches the repository under another spelling (another letter case where the file system ignores case, as the
  PC's does, or a symbolic link) is refused too, and nothing is written into the tree. `qnx-cluster` is built with the
  SDP's compiler against libscreen: it is QNX-derived and is never committed, and no CI job builds it.

### Its tests

[tests/test_sdv_cluster_qnx.py](../../tests/test_sdv_cluster_qnx.py) holds the back end and the Makefile.

- **The source**, read as text: `qnx_cluster.c` includes `screen/screen.h`, POSIX and the cluster's headers only, and
  `cl_app.c` POSIX and the cluster's headers only, neither any header of the safety monitor's; every Screen name
  `qnx_cluster.c` uses is one of the specification's names for the two routes (the window route posting with flags 0,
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
which route draws, what the display shows, which channel order it wants, and where the window sits beside the
launcher, all unverified; whether a signal would interrupt a Screen call at all, or whether
a Screen call returns once a stop has come (the tests' display stands in for a post that waits and for one that never
returns); the identity refusal under the SDP's make on the PC, which these Linux tests do not run; any timing (the
tests' sleeps are margins); and any safety property: the cluster judges nothing.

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
dump, the test pattern and the live loop, with no Screen call, so the tests build and run them on Linux.
`qnx_cluster.c` is the one file here that is not portable: it holds the QNX back end's Screen calls and nothing else,
and builds only with qcc against libscreen.

The renderer includes `cl_state.h` and reads no datagram bytes. A periodic slot's value is drawn only while
`fresh[slot]` is 1; otherwise it is drawn as "--" in grey. The needle is drawn only while `fresh[CL_SLOT_V]` is 1 and
the mode is live, and is hidden otherwise, so it never shows a speed that was not received: a datagram over the
backstop leaves the mode live with `needle_kmh10` at 0. The hazard telltale follows `hazard` while
`present[CL_SLOT_HAZARD]` is 1 and the mode is live, and is grey otherwise. In mode `CL_MODE_NO_DATA` the cluster shows
NO DATA. Every value lies within its display range in `cl_state.h`.

## Tests

[tests/test_sdv_cluster_feed.py](../../tests/test_sdv_cluster_feed.py) holds the feed both ways.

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
| `feed.py` | The feeder: `feed.py play FILE` sends a file's states in turn, each once per 100 ms tick for its hold (JSON lines, or a silent stretch), with no stack; `feed.py broker` sends what the databroker on its own host serves. Its UDP socket is bound to `--bind` and then connected to `--to` and port 7190 before the first read, so no listener snapshot lists it; a refused send is counted and the feeder goes on. Both addresses are IPv4 literals in loopback or RFC 1918, and no argument's value is printed, not even in argparse's own refusals; no option is taken by an abbreviation. A `play` file is refused whole before anything is sent when any line is wrong (a hold over an hour and a slot named with null among them), and each hold is counted, never expanded. `play` needs the standard library and `clfeed.py`; `broker` also needs grpcio and kuksa-client 0.6.0. |
| `deployset.py` | The deploy set for the Orin, beside the stack's bundle and not in it: `write` and `check` keep `wheelhouse.txt` and `feeder-deploy.sha256` current with the two aarch64 locks and the files here; `verify DIR` checks a laid-out set against its manifest and refuses a missing, an extra or an altered file, a symbolic link or anything else that is no regular file, and a manifest that does not name exactly the set (the feeder's files, and each wheel of the set's `wheelhouse.txt` by its sha256, each once). The manifest in the set is anchored by this directory's copy, which the deployed commit's `deploy.sha256` covers and the deployment check compares byte for byte. Standard library only. |
| `feeder-start.sh` | The start line: `feed.py broker` from the deploy set, in the feeder's own venv (`FEED_VENV`), under `taskset -c` on `SDV_CONTAINER_CPUSET`, the stack's own cpuset, which it refuses as the stack does (core 0, 1, 2 or 4 among its rules). The addresses come in as `FEED_BIND` and `FEED_TO`. |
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
  databroker sends in the first tick after it serves.
- **The age bound.** A periodic slot goes absent once its databroker stamp is more than `FEED_AGE_MAX_MS` (500) old, the
  hazard still sent; the age field is the oldest present periodic value's, so the receiver's backstop never fires
  while the feeder keeps its bound. `play` sends the ages its file gives.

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
  here only against a stub on loopback: it is not shown on the Orin, against the stack's own databroker, or with the
  real wheels. The step is driven by a caller's clock in tests and by CLOCK_MONOTONIC only in `cluster-sim` on Linux;
  nothing here runs on QNX.
- **That a display shows these pixels.** The renderer draws into memory; which channel order the board's buffer
  wants, and what the screen shows, remain unverified.
- **Every size.** Any canvas from 320 x 120 up to 16384 on a side is drawn, but that every whole speed and set speed
  has digits of its own is checked at 320 x 120, 321 x 121 and 400 x 150 only, and the goldens at two sizes.
- **aarch64.** The tests here build and run the C on x86_64 only, where an unclamped out-of-range conversion gives LONG_MIN; on
  aarch64 it may saturate instead. Nothing in this tree shows that the qcc build draws as `cluster-sim` does at the edges.
- **Any timing.** Nothing here measures anything, and the feed carries no system figure.
- **That the values are a vehicle's.** They are simulated, and pass through the SDV stack.
- **Any safety property.** The cluster judges nothing; its telltales carry no integrity claim, and the monitor is not
  in its path. Nothing here is certified.
