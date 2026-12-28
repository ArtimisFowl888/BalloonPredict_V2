"""Every number you can tune, in one table.

The defaults are the values fitted to the 2021 and 2022 flights (``docs/validation.md``).

A set of parameters is one row of a NumPy structured array, so the compiled physics reads
``p.diameter`` by name, and a Monte Carlo run is simply many rows. To add a knob: add a
``Spec`` here and use ``p.<name>`` in ``physics.py``. The config file, the command line,
the fitting tool and the dashboard all pick it up from this table.
"""

from __future__ import annotations

import difflib
from typing import NamedTuple

import numpy as np


class Spec(NamedTuple):
    name: str
    default: float
    unit: str
    group: str
    help: str
    low: float   # physically sensible range; used for checks and as fitting bounds
    high: float


SPECS: tuple[Spec, ...] = (
    # ---- balloon ------------------------------------------------------------------
    Spec("diameter", 6.0, "m", "balloon", "Envelope diameter", 0.5, 50),
    Spec("volume_factor", 0.77, "-", "balloon", "Working volume / volume of a sphere of that diameter", 0.3, 1.2),
    Spec("envelope_mass", 2.0, "kg", "balloon", "Envelope, tape, charcoal and shroud", 0.05, 200),
    Spec("payload_mass", 0.7, "kg", "balloon", "Everything hanging below the envelope", 0.0, 200),
    Spec("envelope_cp", 2000.0, "J/kg/K", "balloon", "Specific heat of the film", 500, 4000),
    Spec("absorptivity", 0.97, "-", "balloon", "Fraction of sunlight the envelope absorbs", 0.05, 1.0),
    Spec("emissivity", 0.92, "-", "balloon", "Thermal infrared emissivity (and absorptivity)", 0.02, 1.0),
    # ---- aerodynamics -------------------------------------------------------------
    Spec("drag_ascent", 1.5, "-", "aerodynamics", "Drag coefficient while rising", 0.1, 5.0),
    Spec("drag_descent", 0.5, "-", "aerodynamics", "Drag coefficient while sinking", 0.1, 5.0),
    Spec("added_mass", 0.5, "-", "aerodynamics", "Outside air dragged along, as a fraction of displaced air", 0.0, 1.0),
    # ---- heat exchange ------------------------------------------------------------
    Spec("convection_free", 0.6, "x", "heat", "Multiplier on convection to the atmosphere from the envelope being hot", 0.1, 5.0),
    Spec("convection_forced", 0.75, "x", "heat", "Multiplier on convection to the atmosphere from vertical motion", 0.0, 5.0),
    Spec("convection_inside", 1.0, "x", "heat", "Multiplier on envelope-to-internal-air convection", 0.1, 10.0),
    Spec("expansion_cooling", 1.0, "x", "heat", "1 = internal air cools as it expands on ascent, 0 = ignore", 0.0, 1.0),
    Spec("mouth_inflow", 1.0, "x", "heat", "1 = outside air enters the mouth as the balloon sinks, 0 = ignore", 0.0, 1.0),
    Spec("vent_flow", 0.0, "kg/s", "heat", "Hot air vented while above vent_altitude", 0.0, 10.0),
    Spec("vent_altitude", 60_000.0, "m", "heat", "Altitude above which the vent is open", 0.0, 60_000),
    # ---- launch method ------------------------------------------------------------
    Spec("helium_lift", 0.0, "kg", "launch_method", "Extra lift at release from helium added to the envelope", 0.0, 100),
    Spec("preheat", 10.0, "min", "launch_method", "How long the filled balloon stands in the sun before it is released", 0.0, 120),
    Spec("tow_altitude", 0.0, "m", "launch_method", "Altitude where a helium tow balloon bursts; 0 = no tow", 0.0, 40_000),
    Spec("tow_speed", 5.0, "m/s", "launch_method", "Climb rate under the tow balloon", 0.5, 15),
    # ---- surroundings -------------------------------------------------------------
    Spec("solar_constant", 1361.0, "W/m2", "environment", "Sunlight above the atmosphere at 1 AU", 1000, 1500),
    Spec("ground_albedo", 0.25, "-", "environment", "Sunlight reflected by the ground", 0.0, 0.95),
    Spec("ground_temperature", 293.0, "K", "environment", "Radiating temperature of the ground", 220, 340),
    Spec("ground_emissivity", 0.95, "-", "environment", "Infrared emissivity of the ground", 0.5, 1.0),
    Spec("cloud_fraction", 0.0, "-", "environment", "Cloud cover below the balloon", 0.0, 1.0),
    Spec("cloud_albedo", 0.65, "-", "environment", "Sunlight reflected by cloud", 0.0, 0.95),
    Spec("cloud_top", 3000.0, "m", "environment", "Height of cloud tops", 0.0, 18_000),
    Spec("sky_emissivity", 0.85, "-", "environment", "Infrared emissivity of the whole sky seen from sea level", 0.5, 1.0),
    Spec("sky_ir_floor", 15.0, "W/m2", "environment", "Downward infrared in the stratosphere", 0.0, 150),
    Spec("air_temperature_offset", 0.0, "K", "environment", "Added to the forecast air temperature", -20, 20),
    Spec("use_forecast_air", 1.0, "0/1", "environment", "1 = forecast temperature and pressure, 0 = standard atmosphere", 0, 1),
    # ---- wind error ---------------------------------------------------------------
    Spec("wind_error", 3.2, "m/s", "wind", "Typical forecast error in each wind component above 16 km (Monte Carlo only)", 0.0, 20),
    Spec("wind_error_low", 1.8, "m/s", "wind", "The same below 8 km", 0.0, 20),
    Spec("wind_error_hours", 3.5, "h", "wind", "Time over which the wind error changes", 0.1, 1000),
    Spec("wind_error_depth", 1500.0, "m", "wind", "Height over which the wind error changes", 50, 1e6),
    Spec("wind_memory_hours", 8.0, "h", "wind", "How long a wind error measured in flight stays useful (live tracking only)", 0.1, 1000),
    Spec("wind_memory_depth", 500.0, "m", "wind", "Height over which a wind error measured in flight stays useful (live tracking only)", 10, 1e6),
    # ---- compatibility --------------------------------------------------------------
    Spec("legacy_physics", 0.0, "0/1", "compatibility", "1 = reproduce the EarthSHAB equations, including their errors", 0, 1),
    # ---- launch (set per flight; can also be spread in a Monte Carlo) ----------------
    Spec("launch_time", 0.0, "s", "launch", "Release time, seconds since 1970 UTC", -np.inf, np.inf),
    Spec("launch_lat", 0.0, "deg", "launch", "Launch latitude", -90, 90),
    Spec("launch_lon", 0.0, "deg", "launch", "Launch longitude", -360, 360),
    Spec("launch_elevation", 0.0, "m", "launch", "Launch site height above sea level", -450, 6000),
)

BY_NAME: dict[str, Spec] = {s.name: s for s in SPECS}
NAMES: tuple[str, ...] = tuple(BY_NAME)
LAUNCH_NAMES = tuple(s.name for s in SPECS if s.group == "launch")
DTYPE = np.dtype([(s.name, np.float64) for s in SPECS])


class ParameterError(ValueError):
    """A parameter name or value that cannot be right."""


def check_name(name: str) -> str:
    if name not in BY_NAME:
        close = difflib.get_close_matches(name, NAMES, n=1)
        hint = f" Did you mean '{close[0]}'?" if close else " Run 'shab params' for the list."
        raise ParameterError(f"Unknown parameter '{name}'.{hint}")
    return name


def number(raw, label: str, kind=float):
    """``raw`` as a number, or an error that says which entry is wrong."""
    try:
        return kind(raw)
    except (TypeError, ValueError, OverflowError):
        raise ParameterError(f"{label} = {raw!r} is not a number.") from None


def make(values: dict[str, float] | None = None, n: int = 1) -> np.ndarray:
    """``n`` identical rows: the defaults, with ``values`` on top."""
    rows = np.empty(n, DTYPE)
    for s in SPECS:
        rows[s.name] = s.default
    for name, value in (values or {}).items():
        spec = BY_NAME[check_name(name)]
        value = float(value)
        if not spec.low <= value <= spec.high:
            raise ParameterError(f"{name} = {value:g} {spec.unit} is outside the sensible range {spec.low:g} to {spec.high:g}.")
        rows[name] = value
    return rows


def as_dict(row) -> dict[str, float]:
    return {name: float(row[name]) for name in NAMES}
