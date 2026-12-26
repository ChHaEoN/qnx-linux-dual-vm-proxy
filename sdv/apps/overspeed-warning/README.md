# overspeed-warning: the second app on the Orin's update path

The app reads the vehicle's speed and warns when it is above a limit. The limit is part of the image, so a new limit is
a new version, and `ota-lite` installs it, checks it and rolls it back as it does the hard-brake app.

- **Input:** `Vehicle.Speed` in km/h. A value older than the hazard app's input deadline counts as none.
- **Decision:** on after the speed has stayed above limit plus margin for a short hold; off at the limit or below, and
  off when there is no fresh speed. The app then reports itself `degraded` and does
  not repeat the warning, so a reader takes its "off" for no data.
- **Output:** `Vehicle.DualVm.Overspeed.IsWarning` and `.LimitKmh`, and the eight `AppState` leaves of
  `sdv/apps/hard-brake-hazard/appstate.schema.json` under `Vehicle.DualVm.AppState.OverspeedWarning`.
- **No actuation.** It requests nothing of the car. `IsHazardRequested` is always false.

- **Log:** start, stop, the speed or the databroker lost and back. Never that the warning went on or off, nor how often:
  Regulation (EU) 2021/1958, Annex I, 2.4.2 allows no record of single cases of speeding beyond the function's need.

The driver sees it on the cockpit app: `sdv-cockpit-push` (`sdv/cpp/cockpitpush`) sends the warning and the limit to the
Pi 5, where the main screen shows `OVER 50 km/h` and the links and updates page shows the limit.

**Two limits, two screens.** The limit here is the fixed `limit_kmh` of the image's `config.json`, whatever the road. The
cluster's speed-limit sign shows another one: the limit of the map's lane the car is on (`sdv/cpp/scene/README.md`, M2). The
two are not compared, so the cockpit can warn above 50 km/h beside a sign that says 30, or stay silent at 45 there. When no limit is known
for the lane, or there is no route, the cluster shows no sign, and this app still warns by its own.

## The signals

`appstate.vss.json` holds the app's own ten leaves; they are not in the generated catalogue. The stack loads them when
`SDV_APP_SIGNALS=overspeed-warning` is set (`sdv/stack/README.md`). Without it the databroker refuses the app's writes, the
health check fails at its deadline and the updater rolls back to the app that ran before.

## The image

Two configs stand here: `config.json` (version 1.0.0, 50 km/h) and `config-1.1.0.json` (version 1.1.0, 30 km/h). Put
the binary (`sdv/cpp/overspeed`, for the target's architecture), the `Dockerfile` and one of the two as `config.json` in
an empty directory and build there:

```
docker build --pull=false --network=none --provenance=false --sbom=false \
    --build-arg SDV_APP_VERSION=1.1.0 --build-arg SDV_SOURCES_SHA256=<the pin's> .
```

Its manifest entry has the form of the hazard app's, with the name `overspeed-warning`.

In the updater's first place one app runs at a time, so installing this app there replaces the hazard app until that is installed again. With
`"places": ["overspeed-warning"]` in the manifest and an updater of its own it runs beside it ([sdv/ota](../../ota/README.md), "A place of its
own"). The stack is then started with the signals of both (`SDV_APP_SIGNALS`).

`sdv/drill/overspeed.py` builds the images and drives the whole path: the hazard app, 1.0.0, 1.1.0, a broken version that
rolls back, and the hazard app again (`sdv/drill/README.md`).

## What this does not show

The app is a demonstration on simulated speed. It knows no road sign and no map, and nobody should drive by it.
