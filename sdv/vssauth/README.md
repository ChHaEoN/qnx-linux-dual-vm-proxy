# Who may write what on the databroker

The KUKSA databroker 0.7.1 can check a signed token on every call. Without a key it answers anyone who reaches it. This
directory holds the table of rights, the tool that makes a deployment's tokens and its databroker's certificate, and the
launcher the Python clients start under. A client speaks to the holder of that certificate's key only. **It is off until `SDV_VSS_AUTH` is set**: unset, every container and program starts exactly as before.

## Turning it on

```sh
python3 sdv/vssauth/vss_auth.py make ~/sdv-vss-auth/today --feed vcan     # or --feed ros; 24 hours, --hours up to 168
export SDV_VSS_AUTH=$HOME/sdv-vss-auth/today
python3 sdv/stack/stack.py up ...                                          # and every other start line below
python3 sdv/vssauth/vss_auth.py renew $SDV_VSS_AUTH                        # before the tokens end
```

| start line | what the switch does |
|---|---|
| `sdv/stack/stack.py` | checks every token, gives the databroker the public key and its certificate, reads in its log that it uses both, gives each client its own token |
| `sdv/ota/ota_lite.py` | `--vss-auth DIR` or the variable: the app, the health check and the Pi 5's push; no start and no switch on tokens at their end |
| `sdv/ota/install-reconcile.sh`, the updater's boot unit | `--vss-auth DIR` among the unit's arguments |
| `sdv/vehicle/vehicle.py` | `vss_auth` in its config, never the variable: it renews the tokens at each start, its keeper renews them while it runs, and every part gets its own |
| `sdv/aaos/vhal_launch.py`, `vhal_orin.py` | the tap |
| `sdv/cluster/feeder-start.sh`, `sdv/score/score-start.sh`, `sdv/cpp/carstate/car-state-start.sh`, `sdv/cpp/drivestate/drive-state-start.sh` | the cluster feed, the car state, the drive state |
| the Pi 4's guest | a file of its own, `/data/sdv/vss-auth.env`, with the line `SDV_VSS_AUTH=<dir>`: a deployment made with `--feed guest`. `guest_push.py install` never writes it |
| `sdv-cockpit-push`, `sdv-display-egress` | they have no start script: set `SDV_VSS_TOKEN_FILE` to `$SDV_VSS_AUTH/cockpit-push/token` or `display-egress/token` |

The variable has to be set for each start line. A client started without it speaks no TLS, so the databroker of a deployment
does not hear it; a client started with it never falls back to an open one.

**Requiring it.** By itself a start without a deployment is as good as one with it. Three switches refuse it before a container is started:
`"vss_auth_required": true` in the vehicle's config (`up` and `enable`), `SDV_VSS_AUTH_REQUIRED=1` for `stack.py`, and a file
`/data/sdv/vss-auth-required` in the Pi 4's guest. What holds for a vehicle whose config does not say is one line of
`vehicle.py`, `VSS_AUTH_REQUIRED`.

## The table

`access.py` holds it, with its rules; `vss_auth.py table` prints it. Paths are below `Vehicle.`; a branch stands for its
leaves. A component may read what it writes.

| component | feed | reads | writes (`provide`) | asks for (`actuate`) |
|---|---|---|---|---|
| `kuksa-can-provider` | vcan | - | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Speed` | - |
| `ros-vss-feeder` | ros | - | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Speed`, `Powertrain.Transmission.IsParkLockEngaged`, `DualVm.ParkState.Source`, `DualVm.ControlCommand`, `DualVm.Monitor.CtlClaim` | - |
| `kuksa-mock-provider` | vcan | `DualVm.AppState.HardBrakeHazard.Seq` | `Body.Lights.Hazard.IsSignaling` | - |
| `vss-claim-bridge` | vcan, ros | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Chassis.Wheelbase` | `DualVm.Monitor.VssClaim` | - |
| `car-state` | vcan, ros | `DualVm.Motion.LongitudinalVelocity`, `AngularVelocity.Yaw` | `Acceleration.Lateral`, `TraveledDistance`, `TripMeterReading`, `Powertrain.Range`, `Exterior.AirTemperature` | - |
| `drive-state` | vcan, ros | - | `DualVm.DriveState` | - |
| `hold` | vcan | `DualVm.DriveState.Engagement` | `Powertrain.Transmission.IsParkLockEngaged`, `Chassis.ParkingBrake.IsEngaged`, `DualVm.ParkState.Source` | - |
| `hard-brake-hazard` | vcan | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Body.Lights.Hazard.IsSignaling`, `DualVm.Monitor.VssClaim.Verdict`, `DualVm.Monitor.VssClaim.Reason` | `DualVm.AppState.HardBrakeHazard` | `Body.Lights.Hazard.IsSignaling` |
| `vehicle-view` | guest | - | `DualVm.AppState.VehicleView` | - |
| `overspeed-warning` | vcan, ros | `Speed` | `DualVm.Overspeed`, `DualVm.AppState.OverspeedWarning` | - |
| `ota-lite` | vcan, ros, guest | `DualVm.AppState`, `Speed`, `Powertrain.Transmission.CurrentGear`, `Powertrain.Transmission.IsParkLockEngaged`, `Chassis.ParkingBrake.IsEngaged`, `DualVm.DriveState.Engagement`, `DualVm.ParkState.Source` | - | - |
| `twin-connector` | vcan | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Speed`, `Body.Lights.Hazard.IsSignaling`, `Chassis.Wheelbase`, `DualVm.AppState.HardBrakeHazard` | - | - |
| `aaos-tap` | vcan, ros | `DualVm.Motion.LongitudinalVelocity`, `Speed`, `Chassis.Axle.Row1.SteeringAngle`, `Powertrain.Transmission.CurrentGear`, `Body.Lights.Hazard.IsSignaling` | - | - |
| `cockpit-push` | vcan, ros | `DualVm.Overspeed`, `DualVm.AppState.OverspeedWarning.State` | - | - |
| `display-egress` | vcan, ros | `Speed`, `Powertrain.Transmission.CurrentGear`, `Chassis.Axle.Row1.SteeringAngle`, `DualVm.ControlCommand.SteeringTireAngle`, `Body.Lights.Hazard.IsSignaling`, `DualVm.DriveState.Engagement`, `DualVm.DriveState.TakeoverLevel` | - | - |
| `cluster-feed` | vcan, ros | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `Powertrain.Transmission.CurrentGear`, `Body.Lights.Hazard.IsSignaling`, `DualVm.ControlCommand.Velocity`, `Acceleration.Lateral`, `TraveledDistance`, `TripMeterReading`, `Powertrain.Range`, `Exterior.AirTemperature`, `DualVm.DriveState` | - | - |
| `kuksa-csv-provider-recorder` | vcan | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Speed`, `Body.Lights.Hazard.IsSignaling`, `Chassis.Wheelbase`, `DualVm.AppState.HardBrakeHazard` | - | - |
| `vss-witness` | vcan, ros | `DualVm.Motion.LongitudinalVelocity`, `Acceleration.Longitudinal`, `Chassis.Axle.Row1.SteeringAngle`, `AngularVelocity.Yaw`, `Powertrain.Transmission.CurrentGear`, `Speed`, `Powertrain.Transmission.IsParkLockEngaged`, `DualVm.Monitor.VssClaim`, `DualVm.Monitor.CtlClaim`, `DualVm.ControlCommand` | - | - |

An app provides its own `AppState` branch and nothing another component decides on. The hazard app asks for the light (`actuate`); only the provider
that serves the light says it is on. Tests make their own keys and tokens, under a temporary directory.

## How databroker 0.7.1 does it

Read from its source at the pinned revision (`databroker/src/main.rs`, `authorization/jwt/`, `permissions.rs`) and
`doc/authorization.md`.

- `--jwt-public-key FILE` turns the check on. With no key it logs a warning and runs open, which is why the stack reads the log.
- A token is a JWT in the gRPC metadata `authorization: Bearer ...`, with `sub`, `iss`, `aud` holding `kuksa.val`, `iat`, `exp`
  and `scope`. RSA, EC and Ed25519 keys are taken; this uses Ed25519, as the release statements do.
- A scope is `read`, `provide` or `actuate` and a path. A branch covers its leaves. The pattern for a path takes the digits 0
  and 1 only, so a scope naming `Row2` makes the whole token refused. No path of the table has one; rule P2 checks it.
- `exp` is checked at each call, and an open stream ends when its token does. There is no list of revoked tokens.
- TLS is `--tls-cert` and `--tls-private-key`, the server's side only: a client is known by its token, never by a certificate.
  Both are read once, at its start. `--insecure` means no TLS; a deployment's databroker is started without it.

## Whom a client speaks to

`make` signs one certificate for the databroker, with a key of its own, in the same deployment. It names loopback only
(`127.0.0.1`, `::1`, `localhost`) and is no authority, so it vouches for nothing else. Each client has it as `broker.pem`
beside its token and trusts nothing else: before the first call, with the token on it, leaves the client, the program on the
port has to show that it holds the key. One that does not gets neither the token nor a read, and no value of it is taken.

| client | where the certificate comes from |
|---|---|
| Python under `token_run.py`; ota-lite's reader | `broker.pem` beside the token file; without it the start is refused |
| C++ (`sdvcpp/kuksa.hpp`) | the same; `sdvcpp/channel.hpp` for the four programs that open a channel of their own |
| the CAN provider | `root_ca_path` in the ini the stack writes, and `grpcs://` on its line |
| `sdv-stack-keeper`, `vehicle.py` | `broker/tls.pem` of the deployment: they send no token, and an answer of another program counts as none |
| the cockpit's Android app | it never speaks to the databroker: the tap and the bridge do, and hold the certificate |

`check` refuses a deployment whose certificate is another than `deployment.json` names, whose key does not belong to it, or in
which a client's copy differs. `renew` leaves it as it is. A deployment of format 1, from before there was a certificate, is refused:
make it again, on each host that has one.

## Keys, life and renewal

Each deployment has its own signing key, made by `make` in a 0700 directory outside every git work tree. No other key of the
project is read. The databroker's container gets the public half only, each client's container its own token's directory only,
read-only. Tokens live 24 hours unless `--hours` says otherwise, at most 168.

`renew` signs new tokens with the same key and puts each in place by a rename. It also writes the launcher of the tree it is called from,
so each version of the platform's programs starts with its own. The databroker keeps running. The Python
clients under `token_run.py`, the C++ clients and ota-lite read the file at each call. Two things need a restart or a new
subscription: the CAN provider reads its token once, at its start; and a stream that was open when the old token ended has
ended, so a client that does not subscribe again stops. The stack refuses tokens that end within two hours of its start.

**A vehicle outlives its tokens.** `sdv/vehicle` renews before each start, for as long as the tokens were last given, so the
tokens of a vehicle that was off may have ended. While it runs, its [keeper](../cpp/keeper/README.md) renews them at half of
their life. A second CAN provider then starts beside the first with the new token and takes its place once it passes values
on. The keeper then starts the witness and the lamp's stand-in again. The tap and the connector subscribe again at once when their
stream ends, the hazard app a second later. The databroker ends such a stream with status OK, for the C++ library as for Python: no client
reads it as a refusal.

A stack without that keeper (`stack.py` by hand) renews nothing: there, **make the life longer than the run**. The Pi 4's guest does
not renew its deployment either.

To take rights away early: make a new deployment and restart the databroker and its clients.

## What this does not protect against

- **Root on the Orin, or the login that owns the deployment.** Either reads every token and the signing key, and can stop the
  databroker and start an open one. Membership of the `docker` group is the same as root.
- **A program that takes the port.** It gets no token and its values are not taken, but the vehicle is without its databroker
  for as long as the program holds the port.
- **The switch left off.** Without the variable the databroker and the clients run open, and a client without it takes values
  from whatever has the port. Whoever can edit a start line or its variable can turn both checks off.
- **A stolen token file.** Whoever holds a copy has that component's rights until it ends, from any process that reaches the
  databroker. Nothing ties a token to a process, and there is no list of revoked ones.
- **Another program of the same login.** The host programs (the feeds, the car state, the cockpit push) run as the login that owns the
  deployment, so each of them could read any other's token, and the databroker's key, with which it could stand in for it. Only the
  containers are held to their own.
- **A client's log.** The CAN provider prints its token when its log level is DEBUG. The stack does not set that level. gRPC prints it with
  `GRPC_TRACE`; the launcher, the C++ library and the updater's reader take that variable away before gRPC starts, and `vehicle.py` hands none on.
- **Another host.** The databroker is reached on this host's loopback only, and the launcher, the C++ clients and ota-lite send a token to loopback
  only. A forwarded port would reach a databroker that still asks for a token, over TLS.
- **A component that is itself taken over or wrong.** The CAN provider may write any speed it likes. What comes over the CAN
  bus is not authenticated.
- **A flood.** A process without a token can still connect, and can still ask the reflection service, which is not checked.
- **Time.** `exp` is held to the host's clock. A clock set back makes an ended token good again; a clock set ahead ends every
  token at once.
- **Clients that are not in the table.** With the switch on they are refused, until they are given a row.
- **Everything beside the databroker:** the monitor's port, the bridge to the Pi 5, the cluster's link and the cloud's side
  have their own protections or none.
- **The probes** (`loadcheck`, `ageprobe`, `wheelbaseprobe`) use a throwaway databroker with no tokens, in a namespace of its own.

Does not demonstrate: that a run on the Orin holds with the switch on, any timing, or any security level.
