# sdv/display: the read-only Display

A small service and two pages that show vehicle state on a laptop: the laptop page `/` (cluster and media side by
side, 1366×768 and 1920×1080) and the cluster preview `/cluster` (800×480, landscape, Traditional Chinese: an early
layout preview for the QNX cluster, shown here in a browser). The layout and the media panel come from the owner's Display
prototype. This is the laptop form: the service, the pages, the data interface, a seeded replay and the staleness rules,
all on one host. Nothing here runs on a board.

It shows data and sends none. The service answers GET and HEAD only, the pages request nothing but `GET /telemetry`,
and there is no endpoint that takes a value, a command, a mode change or an e-stop release.

What this does NOT demonstrate: any signal from the vehicle (every value it shows comes from the seeded replay or
the page's own demo); the Orin's egress (a read-only service on the Orin, not written yet); the QNX cluster at 800×480
(the car's cluster is drawn by QNX on the Pi 4, with no browser); the Pi 5's AAOS screen (the media panel is the
laptop's own); a second host on a network; any timing figure.

| file | what it is |
|---|---|
| `server.py` | the HTTP service: pages, `GET /telemetry`, binding rules (standard library only) |
| `telemetry.py` | the record checks, per-field sample times and ages, the 503 rule; the reference the Orin's egress must match |
| `replay.py` | writes records to `telemetry.json`: the seeded drive at 5-10 Hz, or a recording at its own spacing |
| `static/display.js` | the pages' shared client: polling, per-field expiry, watchdog, the seeded demo |
| `static/index.html`, `laptop.css`, `laptop.js` | the laptop page |
| `static/cluster.html`, `cluster.css`, `cluster.js` | the cluster preview and its diagnostic view |
| `schema/telemetry-v2.schema.json` | the record as JSON Schema (draft 2020-12) |
| `samples/valid/`, `samples/invalid/` | records that pass, and records that are refused with the expected code (`expect.json`) |
| `samples/drive-fixture.json` | the seeded drive's values at fixed seeds and times, for Python and the page |
| `mapping.yaml` | where each field comes from on the vehicle, and which are confirmed |

## Run it

Windows (from this folder; `python` works where `py` does not):

```
py -3 server.py
```

then open `http://127.0.0.1:8080/?demo` (laptop page) or `http://127.0.0.1:8080/cluster?demo` (cluster preview). On
Linux, `python3 server.py`. Standard library only, written for Python 3.8 or later and run on 3.12; the pages use no
remote font or script.

The formal pages (`/` and `/cluster` without `?demo`) read `telemetry.json` in the current folder (`--file` names
another). To feed them with the replay, in a second terminal:

```
py -3 replay.py --seed 1
```

The replay's test switches: `--freeze-after S` stops writing after S seconds and keeps running (the page clears),
`--drop FIELD` leaves a field out (it shows "—"), `--malformed-at S` writes one broken record, `--once` writes one
record. The seeded drive is written at `--rate`, 5 to 10 records per second. `--jsonl FILE` replays a recording of v2
records instead, at the recording's own spacing (`--rate` is not used); a line that is not a v2 record stops it.
When Windows keeps refusing a record's rename (another process holds the file), the replay skips that one record, says so
on the console and writes the next as usual; the page lets the last one age out meanwhile.

Tests: `tests/test_sdv_display_telemetry.py`, `_server.py` (real loopback sockets), `_replay.py` and `_pages.py` (the
pages' tables, CSP and request rules, read as files). With Node.js on the host, `_replay.py` compares the page's drive
too and `_pages.py` runs `display.js` against a scripted `/telemetry` on a fake clock.

## The record

`telemetry.json` holds one JSON object, at most 8192 bytes, replaced whole by its writer (a temporary file renamed
over it). Two forms are read.

- **v1, the prototype's:** `timestamp` (Unix seconds), `speed_kmh`, `battery_pct`, `steering_deg`, `orin_c`, `mode`
  (free text, up to 24 characters). Every field is taken as sampled at `timestamp`.
- **v2:** `schema_version` 2, `seq` (1 up), `source` (who wrote it), `timestamp` (the record's time; no field's
  `sampled_at` may be later), the fields `speed_kmh`, `gear` (P/R/N/D), `mode` (manual/autonomous), `estop`
  (engaged/released), `battery_pct`, `steering_deg` (measured, positive left), `steering_target_deg` (the command,
  shown as the target), `orin_c`, and per field `sampled_at` (its sample time; absent means `timestamp`) and `origin`
  (a short label of its source), plus `heartbeat` (per board, the last time it was heard from).

Any field may be absent; an absent field is shown as "—", never as zero. The schema states the types and ranges; the
service checks the same and more:

- the whole record is refused (`ingest` returns the code, the record is not kept) when it is too large, not UTF-8,
  nested deeper than 4, not JSON, not an object, holds a duplicate key or a non-finite number, has a bad schema
  version, timestamp, seq or source, has a `sampled_at`, `origin` or `heartbeat` that is not an object, has a
  timestamp more than 0.2 s ahead of the reader's clock, or is older than the last record (`out-of-order`), or repeats
  the last record from the same `source` with the same `seq` and content and only a new timestamp (`restamped`); a
  writer that restarts at a `seq` it used before sends new content and is accepted;
- a record with the same timestamp as the last is a `duplicate` and refreshes nothing;
- a single field is dropped, and listed under `invalid`, when its type, range, enum or sample time is wrong (a sample
  time later than the record's own timestamp is wrong); a heartbeat for a board other than `orin`, `pi5` and `pi4` is
  listed once as `heartbeat.?`;
- a field whose sample time is not newer than the one kept refreshes nothing: re-sending a value does not make it fresh;
- a v2 record after a v1 record, or the reverse, clears everything kept first.

`GET /telemetry` returns the fields younger than 1.5 s with their ages in `age_ms`, their `origin` labels, each board's
heartbeat as `ok` (younger than 3 s) or `late`, and the names under `stale` and `invalid`. When no field is fresh it
returns 503 with only the stale names. The time the service read the file is never used as a sample time.

## Clocks

Ages are computed once, when a record arrives: the reader's wall clock minus the field's sample time. From then on a
field ages on the reader's monotonic clock, and its age is never less than the wall clock's either: a step back of the
wall clock does not make an old value young again, and a host that was suspended (where the monotonic clock may stop)
does not serve a value held across the suspend. The pages do the same on their own clocks: a value that arrived with
age `a` is dropped 1.5 s − `a` after its request went out (less one render tick), counted on `performance.now` and on
`Date.now`, whichever ends first, and a 2 s watchdog clears the page when no answer arrives at all. The page recovers
by itself when answers come back.

A step back of the writer's clock makes its next records older than the last one kept: they are refused as
`out-of-order`, and the pages show nothing until the clock passes the last record's time again or the service restarts.
This fails safe.

The writer and the reader share one host and one clock: here the laptop, and for the Orin's egress the Orin, which reads
the databroker and serves `/telemetry` itself. The pages use only the ages the service sends and their own clocks, so
the laptop's clock is never compared with the Orin's. A writer on another host than its reader would need the two clocks
agreed: if the reader's clock is behind by more than 0.2 s every record is refused as from the future,
and if it is ahead by 1.5 s or more everything is stale.

## Pages

- **Laptop `/`:** the prototype's two panels (cluster and media), single-panel views, fullscreen, and local music: three
  tracks synthesised in the page, or audio files picked from the laptop, played on the laptop only. The cluster panel
  adds gear, mode, e-stop with its source, the measured wheel angle with the target below it, and the three boards'
  heartbeats. A link opens the cluster preview.
- **Cluster preview `/cluster`:** a fixed 800×480 screen with no scrolling: speed in large type, gear, mode, e-stop with
  its source, battery, the measured wheel angle and target, the Orin's temperature, the three heartbeats, the source
  badge (demo, simulated replay, replay or unlabelled source) and the connection state. One 112×56 px button switches to
  a diagnostic view: each field's state (current, stale, invalid, not provided) and source.
- **Demo (`?demo`, or a page opened from a file):** the seeded drive of `replay.py`, computed in the page from the
  wall clock, so two pages, or a page and a replay with the same seed, compute the same values for a given moment (when
  a field drops out, the demo blanks it at once while a page fed by the replay holds it until it is stale). A yellow
  banner (laptop) or badge (cluster preview) says DEMO the whole time. The formal pages never switch to the demo.
- No source is shown as the vehicle's until the Orin's egress names its prefix: a source other than the demo or a replay
  reads "未標示來源" (unlabelled), and no source at all reads "來源未知" (unknown).
- An e-stop with no current state is shown as unknown, "無有效狀態，不代表安全", never as released. No age or sequence
  number is shown; the pages show status words only (connection good, unstable, bad, lost, connecting, no new data).

## Network boundary

`server.py --bind` takes IPv4 addresses of this host, more than once: loopback, private or link-local only. It refuses
`0.0.0.0` (all interfaces), multicast, the limited broadcast address and public addresses. Only the addresses named
listen: name loopback and the demo network's one address. A request whose `Host` header is not one of those addresses
with the port (or `localhost` on loopback) gets 403, so a page on another site cannot read `/telemetry` through a
re-pointed name. On Windows the port is bound for exclusive use, so a second copy of the service fails to start instead
of sharing it. Every answer, error answers included, carries `Cache-Control: no-store`, `nosniff`, `no-referrer` and a
CSP that allows scripts, styles, connections and images from the page's own origin only (plus `data:` images and
`blob:` media for the local music), no inline code, no other origin and no frames.

The intended deployment, for when the Orin's egress exists:

- Static work: the laptop's Ethernet to the boards' switch's spare port, on its own subnet, bridged to nothing.
- Driving demo: a private access point of its own, with no home LAN and no WAN. The Orin is the first candidate for
  the egress (its wireless interface is to be checked first). Only the read-only record goes to the one named laptop.
  The Orin forwards and bridges nothing between the vehicle network and the access point.
- The Pi 5 stays on the in-car Ethernet only and never joins any Wi-Fi. No adb, no DDS, no ROS topic and no
  control path leaves the vehicle network; the switch is never connected to the demo WLAN. The Pi 4 needs no Wi-Fi.

Example, laptop on the demo subnet with the documentation address 192.0.2.10:

```
py -3 server.py --bind 127.0.0.1 --bind 192.0.2.10
```

and allow inbound TCP 8080 on that interface only (Windows Defender Firewall: a rule for that port, the private
profile, remote addresses limited to the demo subnet).

## Running it as a service

Not run yet: the unit and the kiosk commands below are the intended form, untested. On a Linux host, as an ordinary
user (no root), a user unit:

```
# ~/.config/systemd/user/sdv-display.service
[Unit]
Description=SDV read-only display

[Service]
WorkingDirectory=%h/sdv-display
ExecStart=/usr/bin/python3 %h/sdv-display/server.py --bind 127.0.0.1 --file %h/sdv-display-data/telemetry.json
Restart=on-failure
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ProtectHome=read-only

[Install]
WantedBy=default.target
```

then `systemctl --user daemon-reload`, `systemctl --user enable --now sdv-display`, and `loginctl enable-linger` for
the user if it should start without a login. The service writes no file; `telemetry.json` is written by the source
(here the replay, run as its own process with `--out %h/sdv-display-data/telemetry.json`).

A kiosk view of the laptop's pages, full screen with no browser chrome: `chromium --kiosk
--app=http://127.0.0.1:8080/cluster` on Linux, `msedge --kiosk http://127.0.0.1:8080/cluster
--edge-kiosk-type=fullscreen` on Windows.

## Signals on the vehicle

From `mapping.yaml`; the paths are the kuksa databroker's, written by the ROS→VSS feeder or the CAN path.

| field | status | source |
|---|---|---|
| `speed_kmh` | confirmed | `Vehicle.Speed` (km/h, the magnitude; never from throttle) |
| `gear` | confirmed, 0 open | `Vehicle.Powertrain.Transmission.CurrentGear`: >0 D, <0 R; 0 is park, neutral or none alike, so it is left out |
| `steering_deg` | confirmed | `Vehicle.Chassis.Axle.Row1.SteeringAngle` (degrees, positive left, measured) |
| `steering_target_deg` | confirmed | `Vehicle.DualVm.ControlCommand.SteeringTireAngle` (rad, converted to degrees; shown as the target only) |
| `mode` | no source | Autoware's control mode is not fed to VSS |
| `estop` | no source | none named; shown as unknown |
| `battery_pct` | no source | none in the stack; never made from voltage |
| `orin_c` | no source | would be the Orin's own thermal zone, on the owner's word; never a Pi's temperature |
| heartbeat `orin` | confirmed by design | the egress's own record time |
| heartbeat `pi5`, `pi4` | no source | no reply path from either board is named; shown as unknown |

## Gaps before a vehicle shows here

1. The Orin's read-only egress in C++ (sdvcpp's kuksa client): reads the confirmed paths with the databroker's
   sample times, applies `telemetry.py`'s rules, and serves the same `/telemetry` and pages to the named laptop only.
   Not written. Its source prefix, which the pages would show as the vehicle's, is to be named with it.
2. Sources for mode, e-stop, battery and the Orin's temperature, and the gear 0 case.
3. Liveness of the Pi 5 and the Pi 4: the cluster link to the Pi 4 is one way.
4. The Orin's wireless interface on a private access point, and the Pi 5 kept off it.
5. The car's 800×480 panel: its resolution, USB touch and power are not checked. The cluster preview's layout is the
   design target for the QNX cluster at that size, which QNX's own Screen draws; QNX is not assumed to run Python or a
   browser.
