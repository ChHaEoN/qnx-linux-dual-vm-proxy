# sdv/cpp/display: the Display's egress on the Orin

`sdv-display-egress` reads the vehicle's databroker on the Orin and serves the Display's pages and `GET /telemetry` to a
named laptop on the boards' switch. It is the Orin's form of [sdv/display](../../display/README.md): the same pages, the
same HTTP surface and the same rules, with the databroker in place of a file. It only reads and only answers, but for the request of `--pi4-echo`.

    sdv-display-egress --pages DIR [--databroker 127.0.0.1:PORT] [--port PORT] [--bind ADDR [--client ADDR]...]
                       [--frame-origin http://127.0.0.1:PORT]... [--drive-state] [--cockpit-report F]
                       [--pi4 ADDR | --pi4-echo ADDR]

`DIR` is a copy of `sdv/display` (its `static/` and `schema/`). The databroker's default is `127.0.0.1:55555`, the port's
8080. Without `--bind` it serves on loopback only. An example with documentation addresses, the Orin at 192.0.2.1 and the
laptop at 192.0.2.10 on the switch:

    sdv-display-egress --pages ~/sdv-display --bind 192.0.2.1 --client 192.0.2.10

`--drive-state` adds the driving mode. The two paths it reads are in [drive-state.json](../../vss/drive-state.json) only, and
one path the databroker does not know fails the whole read. So it is an option, as in the cluster's feeder: give it for a
databroker that was started on that file too, as `sdv/stack/stack.py`'s is. `--cockpit-report` names the cockpit agent's
`report.json` on this host and adds the Pi 5's heartbeat. `--pi4` names the Pi 4's address on
the switch and adds two: the Pi 4's own and its cluster's, from the datagram that `cl-sign` on its QNX host sends once a second to
UDP port 7196 ([cl_sign.h](../../cluster/cl_sign.h)). It needs `--bind`. `--pi4-echo`
takes its place where `cl-sign` does not run: the program asks the address with an ICMP echo request each second, with a TTL of 1,
and opens no port. An answer is the Pi 4's sign of life; of the cluster it says nothing, so that stays not known. A host whose
kernel keeps such a socket from the login (`net.ipv4.ping_group_range`), or whose link is not up yet, is told so in one line, and the Pi 4
stays not known until the program gets its socket: it tries each second.
Without an option its field is left out.

| file | what it is |
|---|---|
| `sdv_display_egress.cpp` | the program: arguments, the read ten times a second, start and stop |
| `record.hpp`, `record.cpp` | one read into one telemetry v2 record: `mapping.yaml`'s rows, and `mode_of`'s port |
| `cockpit.hpp`, `cockpit.cpp` | whether the Pi 5 is alive, from the cockpit agent's report |
| `pi4.hpp`, `pi4.cpp` | what the Pi 4 says of itself and of its cluster |
| `telemetry.hpp`, `telemetry.cpp` | the record's checks and each field's age: `telemetry.py`'s port, form v2 |
| `http.hpp`, `http.cpp` | the HTTP service: `server.py`'s routes, headers and refusals |
| `link.hpp`, `link.cpp` | where it may listen |
| `display_vectors.cpp` | the tests' driver of `record`, `cockpit`, `pi4` and `telemetry`; not deployed |

## What it shows

| field | from |
|---|---|
| `speed_kmh` | `Vehicle.Speed` |
| `gear` | `Vehicle.Powertrain.Transmission.CurrentGear`: above 0 D, below 0 R |
| `steering_deg` | `Vehicle.Chassis.Axle.Row1.SteeringAngle` |
| `steering_target_deg` | `Vehicle.DualVm.ControlCommand.SteeringTireAngle`, radians to degrees |
| `hazard` | `Vehicle.Body.Lights.Hazard.IsSignaling` |
| `mode`, with `--drive-state` | `Vehicle.DualVm.DriveState.Engagement` and `.TakeoverLevel` ([The driving mode](../../display/README.md#the-driving-mode)) |
| heartbeat `orin` | the time of the read |
| heartbeat `pi5`, with `--cockpit-report` | a report that says `up` and is no older than three of the agent's polls, looked at with each read |
| heartbeat `pi4`, with `--pi4` or `--pi4-echo` | any such datagram from the named address; its answer to the last request; 0, older than any, once three requests in a row had none |
| heartbeat `cluster`, with `--pi4` | one that says the cluster has posted a picture since the one before; 0, older than any, for one that says it has not |

Everything else has no source on the vehicle and is never sent, so the pages show no value for it: the
e-stop (unknown, and said not to mean safe), the battery and the Orin's temperature. Gear 0 is
park, neutral and none alike, so it is left out too; the last D or R then stays until its age ends it.

The source of every record is `orin:databroker`, and the pages label the prefix `orin:` as the vehicle's.

## When a source is silent

A field's sample time is the databroker's timestamp, never the time it was read, so reading an old value again does not
make it young. 1.5 s after its last sample a field is gone from `/telemetry` and named under `stale`; when none is left
the answer is 503 and the pages clear. A databroker that does not answer is the same: nothing new is kept and every
field runs out. Nothing is filled with zero or simulated. Two fields have rules of their own:

- the hazard lights are written again every second, but their age is not judged here: they are current while the databroker answers
  ([mapping.yaml](../../display/mapping.yaml) has the rule). With every other source silent the answer is therefore still 200,
  with the lights alone;
- a takeover is held until a newer mode ends it, a dead databroker included. A new start of this program knows it again only
  from the databroker.

A heartbeat that stops, the Pi 5's when its link goes down too, reads as late once its last one is older than the limit.

## Who can read it

- **The switch only.** `--bind` needs `--client`. The interface is the one the route to the laptop leaves through. The
  program does not start when that route has a gateway, when the interface is wireless or stands on a wireless one, when
  it does not hold the address, or when it has a default route: the switch has no uplink. The socket is tied to that
  interface, so a request for the same address that comes in another way is not taken, and its answers carry a TTL of 1
  and use no gateway.
- **The named laptops only.** Any other peer is closed with nothing read and nothing sent. At most four.
- **The Pi 4 is only listened to.** Its port takes the eight bytes of one form from the one named address on the switch's
  interface, and nothing is ever sent from it. It is a filter, not authentication: a sender that uses the Pi 4's address can make a
  stopped cluster look alive on this page.
- **The address by its name.** A request whose `Host` is not the bound address with the port, or `localhost`, gets 403.
- **No frames.** No page may show these pages in a frame, unless `--frame-origin` names it: `http://127.0.0.1:PORT` or
  `http://localhost:PORT`, a page the laptop itself serves, at most four. Who may
  read stays as it is: the frame's requests come from the laptop's browser like any other.
- **Nothing to send to.** GET and HEAD of a fixed list; every other method is 405. The databroker is called with
  `GetValues` alone, and only on loopback.

There is no password and no encryption. A device on the switch that takes the laptop's address reads what the laptop
reads. The interface is checked once, at the start: a default route added to it later is not noticed, and the socket's
own ties are what still hold then. The Orin's packet forwarding is the host's own setting and is not looked at.

## Tests

[tests/test_sdv_display_egress.py](../../../tests/test_sdv_display_egress.py) holds the port to `telemetry.py` on its
samples and on seeded records, the routes and headers to `server.py`'s, and the record to hand-worked numbers; it runs the
program against a stub databroker, and in network namespaces of its own for the switch's rules.

## What this does not demonstrate

- That it runs on the Orin, or that a laptop reads it over the real switch.
- That the values are a real vehicle's: the stack it reads is a simulation.
- Anything about speed or load.
