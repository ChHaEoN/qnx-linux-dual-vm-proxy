"""cockpit_table.py -- the cockpit settings the Orin's cockpit agent reads from the Pi 5's VHAL, and what each may hold
(sdv/aaos; the cockpit specification is in the project's design notes).

THE TABLE. Seven display-unit properties and HVAC_TEMPERATURE_SET in five areas. Each entry has its key (a global
property by its id, `0x1140050e`; an area property as id:area, `0x15600503:0x1`, the form the units service's state file
uses), its id, its area (0 for a global), its kind, the codes it may hold, and its direction:

    key               label (not a code path)                         kind  allowed codes            direction
    0x1140050e        HVAC_TEMPERATURE_DISPLAY_UNITS                  enum  0x31, 0x30               report + settable
    0x11400600        DISTANCE_DISPLAY_UNITS                          enum  0x23, 0x24               report + settable
    0x11400601        FUEL_VOLUME_DISPLAY_UNITS                       enum  0x41, 0x42               report + settable
    0x11400602        TIRE_PRESSURE_DISPLAY_UNITS                     enum  0x70, 0x71, 0x72         report + settable
    0x11400603        EV_BATTERY_DISPLAY_UNITS                        enum  0x60, 0x64, 0x65         report + settable
    0x11200604        FUEL_CONSUMPTION_UNITS_DISTANCE_OVER_VOLUME     bool  true, false              report + settable
    0x11400605        VEHICLE_SPEED_DISPLAY_UNITS                     enum  0x01, 0x90, 0x91         report only
    0x15600503:0x1    HVAC_TEMPERATURE_SET, row 1 left                temp  17.5 to 32.5, 0.5 steps  report + settable
    0x15600503:0x4    HVAC_TEMPERATURE_SET, row 1 right               temp  the same                 report + settable
    0x15600503:0x10   HVAC_TEMPERATURE_SET, row 2 left                temp  the same                 report only
    0x15600503:0x40   HVAC_TEMPERATURE_SET, row 2 right               temp  the same                 report only
    0x15600503:0x20   HVAC_TEMPERATURE_SET, row 2 centre              temp  the same                 report only

The allowed codes are each property's configArray as the AAOS emulator image printed it (`cmd car_service
get-carpropertyconfig`), by number. The labels are AOSP's property names, for a reader only: no code path compares a
label, and no VehicleUnit name stands anywhere in a code path (most of those names were not read on a device). The
temperature is in Celsius whatever the display unit; its grid is the configArray's first three numbers, in tenths of a
degree: 175, 325 and 5, the Pi 5's (the Android 15 emulator's is 160, 280 and 5). A value off the grid is not allowed,
never rounded. Speed display units and the rear-row temperatures are report only: a flip from the cloud would change how
speed reads to the driver. The board may offer a different set; a code the board does not list is to be dropped here.

Nothing ADAS or driving is here, nor the bridge's six rows, nor defrost, fan, AC or power: the table excludes them by
rule. The set of keys and codes equals the units service script's (device/car_units_persist.sh, its KEYS and `canon`),
which restores the settable ones and the speed display units on the Pi 5; the rear areas are read here only.

Standard library only. Nothing here is a result: every number is the emulator image's configArray or its id.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, Tuple, Union

Value = Union[int, float, bool]

KINDS: Tuple[str, ...] = ("enum", "bool", "temp")
TEMP_SET_ID = 0x15600503
TEMP_GRID: Tuple[int, int, int] = (175, 325, 5)   # the Pi 5's configArray: min, max and step, tenths of a degree Celsius


@dataclass(frozen=True)
class Entry:
    key: str
    label: str
    prop_id: int
    area: int
    kind: str
    allowed: Tuple[int, ...]
    settable: bool


def key_of(prop_id: int, area: int) -> str:
    """The entry's key: `0x%08x` for a global (area 0), `0x%08x:0x%x` for an area."""
    return "0x%08x" % prop_id if area == 0 else "0x%08x:0x%x" % (prop_id, area)


def _e(label: str, prop_id: int, area: int, kind: str, allowed: Tuple[int, ...], settable: bool) -> Entry:
    return Entry(key_of(prop_id, area), label, prop_id, area, kind, allowed, settable)


ENTRIES: Tuple[Entry, ...] = (
    _e("HVAC_TEMPERATURE_DISPLAY_UNITS", 0x1140050e, 0, "enum", (0x31, 0x30), True),        # configArray [49, 48]
    _e("DISTANCE_DISPLAY_UNITS", 0x11400600, 0, "enum", (0x23, 0x24), True),                # [35, 36]
    _e("FUEL_VOLUME_DISPLAY_UNITS", 0x11400601, 0, "enum", (0x41, 0x42), True),             # [65, 66]
    _e("TIRE_PRESSURE_DISPLAY_UNITS", 0x11400602, 0, "enum", (0x70, 0x71, 0x72), True),     # [112, 113, 114]
    _e("EV_BATTERY_DISPLAY_UNITS", 0x11400603, 0, "enum", (0x60, 0x64, 0x65), True),        # [96, 100, 101]
    _e("FUEL_CONSUMPTION_UNITS_DISTANCE_OVER_VOLUME", 0x11200604, 0, "bool", (), True),     # BOOLEAN, []
    _e("VEHICLE_SPEED_DISPLAY_UNITS", 0x11400605, 0, "enum", (0x01, 0x90, 0x91), False),    # [1, 144, 145]
    _e("HVAC_TEMPERATURE_SET row 1 left", TEMP_SET_ID, 0x1, "temp", (), True),
    _e("HVAC_TEMPERATURE_SET row 1 right", TEMP_SET_ID, 0x4, "temp", (), True),
    _e("HVAC_TEMPERATURE_SET row 2 left", TEMP_SET_ID, 0x10, "temp", (), False),
    _e("HVAC_TEMPERATURE_SET row 2 right", TEMP_SET_ID, 0x40, "temp", (), False),
    _e("HVAC_TEMPERATURE_SET row 2 centre", TEMP_SET_ID, 0x20, "temp", (), False),
)
BY_KEY: Dict[str, Entry] = {e.key: e for e in ENTRIES}
PROP_IDS: Tuple[int, ...] = tuple(dict.fromkeys(e.prop_id for e in ENTRIES))   # each id read once, in this order


def temp_on_grid(value: float) -> bool:
    """value is a temperature from 17.5 to 32.5 in 0.5 steps (TEMP_GRID); never rounded."""
    if not math.isfinite(value):
        return False
    tenths = value * 10
    lo, hi, step = TEMP_GRID
    return tenths.is_integer() and lo <= tenths <= hi and (int(tenths) - lo) % step == 0


def allowed_value(entry: Entry, value: object) -> bool:
    """value is one the entry may hold: one of its codes (an int, never a bool), a bool, or a float on the grid."""
    if entry.kind == "enum":
        return type(value) is int and value in entry.allowed
    if entry.kind == "bool":
        return type(value) is bool
    return type(value) is float and temp_on_grid(value)
