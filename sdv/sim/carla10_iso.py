"""carla10_iso.py -- CARLA 1.0's vehicle axes and steering law onto the slice's ISO 8855 signs (sdv/sim), for Phase 9.

SDV Phase 9's CARLA 1.0 switch (the project's local design notes, not in this tree): the one place the conversion is written
for CARLA 1.0, the simulator of the native Autoware path. carla_iso.py stays Phase 7's, for 0.9.16, and carla010_iso.py
Phase 8's, for 0.10.0; nothing here imports either. slice.dbc carries ISO 8855 signs (X forward, Y left, Z up; steering
angle and yaw rate positive left, that is counterclockwise seen from above); a source in other axes converts before
encoding. sdv/carla10/follow10.py writes the 1.0 take and sdv/carla10/encode10.py turns it into a recording through this
module.

    CARLA 1.0'S CONVENTIONS, AS THE READS OF THE CARLA 1.0 TAKES FOUND THEM (CONVENTIONS below; C1 and P1 are two of them)
    - ActorSnapshot.get_angular_velocity() is in deg/s, its z positive in a right turn (C1: w[2] against the transform's
      yaw over elapsed_s); the switch's probe read the actor's get_angular_velocity() the same way.
    - carla.VehicleControl.steer as applied, in [-1, 1], positive steers right (C1: its sign against the yaw rate's in turns).
    - get_velocity() is world-frame, as get_acceleration(): only their dot products with the forward vector are used, so a
      frame common to the three vectors is all the conversion needs (C1: v against the origin's motion by positions).
    - The steering curve is read whole and is the flat curve: 1.0's read has no class-default prefix (follow10.py).
    - The point: kind 4's v, a_x and psi_dot are the snapshot's, at get_velocity()'s point, taken (INFERRED) as on the axis
      ahead of the actor origin (P1 and its re-check); a_x there differs from base_link's in turns by the centripetal
      term. The yaw rate is the same at every point of the body.

    THE STEERING LAW (d1, chosen by Phase 7's rule, the smaller worst rule-26 residual): delta [deg, ISO] = K1 x s + K2 x s x
    |v|, s the applied steer and v the take's speed along the forward vector, with K1 and K2 PROBED below; the form was fixed
    before the fit, which was least squares on rule 26's model over the takes' steps inside its window. INFERRED:
    the law's error over the steer's and the speed's range lands in profile 6's understeer row, read with its envelope.

    ISO 8855 FROM CARLA 1.0
    - v [m/s] = v . fwd and a_x [m/s^2] = a . fwd, world-frame vectors (a reversing car's speed negative);
    - delta [deg] = K1 x s + K2 x s x |v|: the coefficients carry ISO's sign (a right steer gives a negative angle);
    - psi_dot [deg/s] = -w[2]: CARLA's positive-right rate, negated, already in deg/s;
    - gear = get_control()'s gear (g1), by Phase 7's rule: reverse set exactly when the gear is -1. Under the
      native interface's acceleration control the gear reads 0 on every frame (follow10.py's ZERO_CONTROL), so kind 4's
      gear slot is 0 and checks nothing: rule 27 never checks gear 0.

DOES NOT SHOW: that the law holds beyond the takes it was read on (the taxi, Town 10, the flat curve, the planner's speeds),
the mechanism behind it, any Ackermann geometry (no wheel angle is in a take), where get_velocity()'s point lies (INFERRED),
or anything about the gear.
"""
from __future__ import annotations

import math
from typing import Any, Dict, Mapping, Sequence, Tuple

CARLA_VERSION = "1.0"
# The conventions, named, each with how it was read (READ: a read of the takes or a probe; LIB: the installed client;
# INFERRED) and the read or source it rests on. C1, P1 and D.json are reads of the CARLA 1.0 takes, in the project's
# local design notes, not in this tree.
CONVENTIONS: Dict[str, Tuple[str, str, str]] = {
    "axes": ("left-handed: x forward, y right, z up", "INFERRED", "C1: the three conventions below hold together in it"),
    "angular_velocity_unit": ("degrees/s", "READ", "C1 (the snapshot's w[2] against the yaw's rate); the switch's probe (the actor's)"),
    "w_z_turn_sign": ("positive turning right", "READ", "C1: w[2] the same sign as the transform's yaw rate in turns"),
    "steer": ("positive right", "READ", "C1: the applied steer the same sign as w[2] in turns"),
    "velocity_frame": ("world frame", "READ", "C1: v against the origin's motion by positions, through every heading"),
    "velocity_point": ("on the axis ahead of the actor origin", "INFERRED", "P1 (along; its re-check's timing read)"),
    "steering_law": ("K1 x s + K2 x s x |v| on the flat curve", "READ", "D.json: d1 by Phase 7's rule"),
    "steering_curve": ("the flat curve, read whole", "READ", "follow10.py FLAT_CURVE: the switch's probes"),
    "gear": ("get_control()'s gear, 0 under acceleration control", "READ", "follow10.py ZERO_CONTROL: the switch's probes"),
}
# PROBED (D.json, d1; a read in the local design notes): K1 [deg], the law's angle per unit of applied steer,
# fitted by least squares on rule 26's model over the takes' steps inside its window.
# The coefficient was fitted locally; the readings are not published.
K1 = -58.340619992119166
# PROBED (D.json, d1; a read in the local design notes): K2 [deg s/m], the law's speed term per unit of applied steer,
# fitted with K1. The coefficient was fitted locally; the readings are not published.
K2 = -0.23773962620256564
# READ (follow10.py's FLAT_CURVE; the switch's probes): the vehicle's steering curve, read whole, the law was read on.
FLAT_CURVE: Tuple[Tuple[float, float], ...] = ((0.0, 1.0), (120.0, 1.0))


class ConversionError(ValueError):
    """A 1.0 step or reading this module refuses (a steer out of range, a speed or steer not a number, a gear against
    reverse, a vector that is not three finite numbers)."""


def _number(x: Any, what: str) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
        raise ConversionError("%s %r is not a finite number" % (what, x))
    return float(x)


def _vec3(x: Any, what: str) -> Tuple[float, float, float]:
    """A step's vector as exactly three finite numbers (follow10.py writes three), refused otherwise: zip would truncate."""
    if not isinstance(x, (list, tuple)) or len(x) != 3:
        raise ConversionError("%s %r is not a vector of three numbers" % (what, x))
    return _number(x[0], what), _number(x[1], what), _number(x[2], what)


def longitudinal(vec_world: Sequence[float], forward_world: Sequence[float]) -> float:
    """The component of a world vector along the vehicle's unit forward vector, both in one frame (the mirror into ISO's
    axes preserves the dot product)."""
    return float(sum(a * b for a, b in zip(vec_world, forward_world)))


def yaw_rate_to_iso(omega_z_deg_s: float) -> float:
    """The z component of CARLA 1.0's angular velocity [deg/s, positive right] as an ISO 8855 yaw rate [deg/s]."""
    return -float(omega_z_deg_s)


def delta_iso_deg(steer: Any, v: Any) -> float:
    """The applied steer (-1..1, positive right) at the speed v [m/s] as an ISO 8855 single-track steering angle [deg,
    positive left]: K1 x s + K2 x s x |v|."""
    s = _number(steer, "steer")
    if not -1.0 <= s <= 1.0:
        raise ConversionError("steer %r outside -1..1" % (steer,))
    speed = _number(v, "speed")
    return K1 * s + K2 * s * abs(speed)


def gear_of(gear: Any, reverse: Any) -> int:
    """get_control()'s gear, refused unless it is an integer of -1 or more and reverse is set exactly when it is -1."""
    if isinstance(gear, bool) or not isinstance(gear, int) or gear < -1:
        raise ConversionError("gear %r is not -1, 0 or a forward gear number" % (gear,))
    if not isinstance(reverse, bool) or reverse != (gear == -1):
        raise ConversionError("gear %r with reverse %r: reverse must be set exactly when the gear is -1" % (gear, reverse))
    return int(gear)


def convert(step: Mapping[str, Any]) -> Tuple[float, float, float, float, int]:
    """One 1.0 steps.jsonl record (CARLA's axes and units) as the five kind 4 values in ISO 8855:
    (v [m/s], a_x [m/s^2], delta [deg], psi_dot [deg/s], gear). v, a, fwd and w must each be three finite numbers."""
    fwd = _vec3(step["fwd"], "fwd")
    v = longitudinal(_vec3(step["v"], "v"), fwd)
    a, w = _vec3(step["a"], "a"), _vec3(step["w"], "w")
    return (v, longitudinal(a, fwd), delta_iso_deg(step["steer"], v), yaw_rate_to_iso(w[2]), gear_of(step["gear"], step["reverse"]))
