"""access.py -- who may read and who may write which VSS path on a databroker (sdv/vssauth).

Standard library only. ACCESS is the table: one row per component, in the databroker's own three rights (its
doc/authorization.md at 0.7.1): `read`; `provide`, writing a signal's value; `actuate`, asking for an actuator's target
value. Each right names VSS paths; a branch stands for every leaf below it. provide and actuate include read.

  scopes(component)  the component's `scope` claim, one word per right and path
  allowed(component, right, leaves)  the leaves of a catalogue the component holds the right on
  problems(leaves)  what is wrong with the table against a catalogue; [] when it holds

THE RULES problems() holds the table to
  P1  every path is a leaf or a branch of the catalogue, or one of a component whose signals are its own small file
      (OWN_CATALOGUE: vehicle-view on the Pi 4's guest; overspeed-warning, whose file the stack loads on SDV_APP_SIGNALS;
      cockpit-push, which reads that file's signals)
  P2  every scope word is one databroker 0.7.1 can parse. Its pattern for a path takes the digits 0 and 1 only
      (databroker/src/authorization/jwt/scope.rs: [A-Z][a-zA-Z0-1]*), and one word it cannot parse refuses the whole token
  P3  within one feed no two components may provide the same leaf (attribution.py's one-writer rule)
  P4  a component of class app provides nothing another component decides on, but its own AppState branch: that is the
      app's report on itself, and the updater's health check is there to read it
  P5  only one component may actuate a leaf, and it may not provide it: the app asks for the light, the provider that
      serves the light says whether it is on

DECIDES is what each component acts on, not only shows.

Does not demonstrate: that a writer writes true values. A right says who may write a signal, never that the value is right.
"""
from __future__ import annotations

import re
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Sequence, Tuple

V = "Vehicle.DualVm.Motion.LongitudinalVelocity"
A_X = "Vehicle.Acceleration.Longitudinal"
A_Y = "Vehicle.Acceleration.Lateral"
STEER = "Vehicle.Chassis.Axle.Row1.SteeringAngle"
YAW = "Vehicle.AngularVelocity.Yaw"
GEAR = "Vehicle.Powertrain.Transmission.CurrentGear"
SPEED = "Vehicle.Speed"
PARK = "Vehicle.Powertrain.Transmission.IsParkLockEngaged"
PARKING_BRAKE = "Vehicle.Chassis.ParkingBrake.IsEngaged"
PARK_SOURCE = "Vehicle.DualVm.ParkState.Source"      # sdv/vss/drive-state.json
PARKED = (SPEED, GEAR, PARK, PARKING_BRAKE, "Vehicle.DualVm.DriveState.Engagement")      # ota_lite.PARKED's leaves
WHEELBASE = "Vehicle.Chassis.Wheelbase"
HAZARD = "Vehicle.Body.Lights.Hazard.IsSignaling"
SLOTS = (V, A_X, STEER, YAW, GEAR)
CONTROL = "Vehicle.DualVm.ControlCommand"
VSS_CLAIM = "Vehicle.DualVm.Monitor.VssClaim"
CTL_CLAIM = "Vehicle.DualVm.Monitor.CtlClaim"
APPSTATE = "Vehicle.DualVm.AppState"
HAZARD_APP = APPSTATE + ".HardBrakeHazard"
VIEW_APP = APPSTATE + ".VehicleView"
OVERSPEED_APP = APPSTATE + ".OverspeedWarning"
OVERSPEED = "Vehicle.DualVm.Overspeed"
ODO = "Vehicle.TraveledDistance"
TRIP = "Vehicle.TripMeterReading"
RANGE = "Vehicle.Powertrain.Range"
AIR = "Vehicle.Exterior.AirTemperature"

DRIVE = "Vehicle.DualVm.DriveState"      # sdv/vss/drive-state.json

RIGHTS = ("read", "provide", "actuate")
FEEDS = ("vcan", "ros")

# component -> class, the feeds it runs beside, its rights. The names are attribution.py's where it has one.
ACCESS: Dict[str, Dict[str, Any]] = {
    "kuksa-can-provider": {"class": "platform", "feeds": ("vcan",), "provide": SLOTS + (SPEED,)},
    "ros-vss-feeder": {"class": "platform", "feeds": ("ros",), "provide": SLOTS + (SPEED, PARK, PARK_SOURCE, CONTROL, CTL_CLAIM)},
    "kuksa-mock-provider": {"class": "platform", "feeds": ("vcan",), "read": (HAZARD_APP + ".Seq",), "provide": (HAZARD,)},
    "vss-claim-bridge": {"class": "platform", "feeds": FEEDS, "read": SLOTS + (WHEELBASE,), "provide": (VSS_CLAIM,)},
    "car-state": {"class": "platform", "feeds": FEEDS, "read": (V, YAW), "provide": (A_Y, ODO, TRIP, RANGE, AIR)},
    "drive-state": {"class": "platform", "feeds": FEEDS, "provide": (DRIVE,)},
    "hold": {"class": "platform", "feeds": ("vcan",), "read": (DRIVE + ".Engagement",), "provide": (PARK, PARKING_BRAKE, PARK_SOURCE)},
    "hard-brake-hazard": {"class": "app", "feeds": ("vcan",), "read": (V, A_X, HAZARD, VSS_CLAIM + ".Verdict", VSS_CLAIM + ".Reason"),
                          "provide": (HAZARD_APP,), "actuate": (HAZARD,)},
    "vehicle-view": {"class": "app", "feeds": ("guest",), "provide": (VIEW_APP,)},
    "overspeed-warning": {"class": "app", "feeds": FEEDS, "read": (SPEED,), "provide": (OVERSPEED, OVERSPEED_APP)},
    "ota-lite": {"class": "platform", "feeds": FEEDS + ("guest",), "read": (APPSTATE,) + PARKED + (PARK_SOURCE,)},
    "twin-connector": {"class": "platform", "feeds": ("vcan",), "read": SLOTS + (SPEED, HAZARD, WHEELBASE, HAZARD_APP)},
    "aaos-tap": {"class": "platform", "feeds": FEEDS, "read": (V, SPEED, STEER, GEAR, HAZARD)},
    "cockpit-push": {"class": "platform", "feeds": FEEDS, "read": (OVERSPEED, OVERSPEED_APP + ".State")},
    "display-egress": {"class": "platform", "feeds": FEEDS, "read": (SPEED, GEAR, STEER, CONTROL + ".SteeringTireAngle", HAZARD,
                                                                     DRIVE + ".Engagement", DRIVE + ".TakeoverLevel")},
    "cluster-feed": {"class": "platform", "feeds": FEEDS,
                     "read": (V, A_X, STEER, GEAR, HAZARD, CONTROL + ".Velocity", A_Y, ODO, TRIP, RANGE, AIR, DRIVE)},
    "kuksa-csv-provider-recorder": {"class": "platform", "feeds": ("vcan",),
                                    "read": SLOTS + (SPEED, HAZARD, WHEELBASE, HAZARD_APP)},
    "vss-witness": {"class": "platform", "feeds": FEEDS, "read": SLOTS + (SPEED, PARK, VSS_CLAIM, CTL_CLAIM, CONTROL)},
}
# What each component acts on; a component left out only shows, records or sends what it reads.
DECIDES: Dict[str, Tuple[str, ...]] = {
    "kuksa-mock-provider": (HAZARD_APP + ".Seq",),      # a request ends with the heartbeat of the application that made it
    "hard-brake-hazard": (V, A_X, HAZARD),              # the light it holds: off is the driver's doing
    "vss-claim-bridge": SLOTS + (WHEELBASE,),
    "ota-lite": (APPSTATE,) + PARKED + (PARK_SOURCE,),
    "hold": (DRIVE + ".Engagement",),
    "car-state": (V, YAW),
    "overspeed-warning": (SPEED,),
    "aaos-tap": (V, SPEED, STEER, GEAR, HAZARD),
    "cluster-feed": (V, A_X, STEER, GEAR, HAZARD, CONTROL + ".Velocity", A_Y, ODO, TRIP, RANGE, AIR, DRIVE),
}
OWN_APPSTATE = {"hard-brake-hazard": HAZARD_APP, "vehicle-view": VIEW_APP, "overspeed-warning": OVERSPEED_APP}
OWN_CATALOGUE = ("vehicle-view", "overspeed-warning", "cockpit-push")

# scope.rs's pattern for a path without a wildcard; the table uses no wildcard.
SCOPE_PATH = re.compile(r"[A-Z][a-zA-Z0-1]*(?:\.[A-Z][a-zA-Z0-1]*)*")


def components(feed: str) -> List[str]:
    return [c for c, row in ACCESS.items() if feed in row["feeds"]]


def scopes(component: str, access: Mapping[str, Mapping[str, Any]] = ACCESS) -> str:
    row = access[component]
    return " ".join("%s:%s" % (right, path) for right in RIGHTS for path in row.get(right, ()))


def below(path: str, leaf: str) -> bool:
    return leaf == path or leaf.startswith(path + ".")


def allowed(component: str, right: str, leaves: Iterable[str], access: Mapping[str, Mapping[str, Any]] = ACCESS) -> FrozenSet[str]:
    paths: Sequence[str] = access[component].get(right, ())
    return frozenset(x for x in leaves if any(below(p, x) for p in paths))


def problems(leaves: Iterable[str], access: Mapping[str, Mapping[str, Any]] = ACCESS,
             decides: Mapping[str, Sequence[str]] = DECIDES) -> List[str]:
    known = sorted(leaves)
    out: List[str] = []
    for comp, row in access.items():
        for right in RIGHTS:
            for path in row.get(right, ()):
                if comp not in OWN_CATALOGUE and not any(below(path, x) for x in known):
                    out.append("P1 %s: %s is not in the catalogue" % (comp, path))
                if not SCOPE_PATH.fullmatch(path):
                    out.append("P2 %s: databroker 0.7.1 cannot parse %s in a scope" % (comp, path))
    for feed in FEEDS + ("guest",):
        here = [c for c, row in access.items() if feed in row["feeds"]]
        for right in ("provide", "actuate"):
            for i, a in enumerate(here):
                for b in here[i + 1:]:
                    for p in access[a].get(right, ()):
                        for q in access[b].get(right, ()):
                            if below(p, q) or below(q, p):
                                out.append("%s %s feed: %s and %s may both %s %s"
                                           % ("P3" if right == "provide" else "P5", feed, a, b, right, q if below(p, q) else p))
    for comp, row in access.items():
        for p in row.get("provide", ()):
            if row["class"] == "app" and p != OWN_APPSTATE.get(comp):
                for other, acts_on in decides.items():
                    if other != comp and any(below(p, q) or below(q, p) for q in acts_on):
                        out.append("P4 the app %s may provide %s, which %s decides on" % (comp, p, other))
            if any(below(p, q) or below(q, p) for q in row.get("actuate", ())):
                out.append("P5 %s may both provide and actuate %s" % (comp, p))
    return out
