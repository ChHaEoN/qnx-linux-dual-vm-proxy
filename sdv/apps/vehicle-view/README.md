# sdv/apps/vehicle-view: the Linux guest's first app

A containerised app for the Raspberry Pi 4's Linux guest. It listens for the cluster feed, v1 and v2 (QCF2) (UDP, `sdv/cluster/clfeed.py`),
and serves a read-only web page of the vehicle state: its own version, speed, gear, steering and whether a target speed is
arriving. A value that is not arriving reads "missing"; a value is never kept past the Display's age bound.

## What is here

| file | what it is |
|---|---|
| `app.py` | The entry point: the feed to a Display telemetry record, the Display's own read-only service (`sdv/display/server.py`, unchanged) on the guest's address with this page, and the AppState heartbeat through kuksa-client. The module docstring is the specification. |
| `static/` | The page: `index.html`, `vehicle-view.js` (two GETs, `textContent` only), `vehicle-view.css`. |
| `appstate.vss.json` | The databroker's signal file for the guest: the eight AppState leaves of `Vehicle.DualVm.AppState.VehicleView`, and nothing else. |
| `Dockerfile` | The image. The build context is `sdv/`; the base and the arm64 lock are hard-brake-hazard's. `APP_VERSION` and `APP_MODE` (`run`, or `broken` for the updater's rollback test) go into `/app/build.json`. |

## Inputs and outputs

- **Reads** UDP datagrams of the cluster feed (v1, 48 bytes, or QCF2, 96 bytes beginning `QCF2`, as the cluster's own step tells them apart) on the guest's address (port `clfeed.PORT`, 7190, unless `VV_FEED_PORT`).
  The feeder on the Orin sends it here beside the cluster when its start line has the guest's address (`FEED_TO2`,
  [feeder-start.sh](../../cluster/feeder-start.sh) and [score-start.sh](../../score/score-start.sh); `addresses.pi4_guest` in
  [sdv/vehicle](../../vehicle/README.md)).
  Its drop rules and the receiver's age backstop apply; a dropped datagram is counted and shows nothing.
  A datagram that is not newer than the last accepted one is dropped too, unless the feed had stopped (a feeder that started
  again), and with `VV_FEED_PEER` set so is one from any other address. That check does not authenticate the feeder.
- **Times** come from the wall clock read once at the start and the time since boot, for the records and for their reader:
  a clock set while the app runs neither hides a live feed nor makes an old value look new.
- **v2's added values** (a_y, odometer, trip, range, outside temperature, engagement, takeover level and time left) are on
  `GET /view.json` under `extra`, by the cluster's own Python decoder and conversion (`clfeed.decode2`, `state_from_feed2`; the
  image already carries `clfeed.py`). A value that is absent, dropped or stale is `null`, never 0.
- **Serves** `GET /` (the page), `GET /telemetry` (the Display service's fresh fields), `GET /view.json` (the version and the
  target speed) and the Display's other pages, on TCP 8080 of the guest's address and of loopback. GET and HEAD only.
- **Publishes** the eight AppState leaves to the databroker on `127.0.0.1:55555`: `running` once its sockets are open, whether
  or not a feed arrives. It requests no actuation.

The updater starts it with `--network host --read-only`, a 16 MB tmpfs at `/out` (where `telemetry.json` goes) and the
environment `APP_IMAGE_ID`, `KUKSA_ADDRESS`, `HBH_LOG` and, given `--feed-peer`, `VV_FEED_PEER`; `VV_BIND` is not among them, so the app takes the address of `eth0`.
`VV_FEED_PEER` is an IPv4 literal in loopback or RFC 1918; a datagram from another address is counted as `foreign`, the first
one is logged (`feed-refused`), and the page then says "feed from another address refused". Without it
a forged high seq still cannot hold the feeder off for good: the order rule is the cluster's (`clfeed.Run`), and a second run
of another clock that goes on for a second takes the place of the one shown.

## What this does NOT demonstrate

That the values are right (they are shown as the feed sends them, and are simulated), or any timing. The app has run in the
guest on the board, functionally. Tests: `tests/test_sdv_vehicle_view.py`.
