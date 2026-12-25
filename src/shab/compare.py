"""Put a real flight next to the model, and tune the model to real flights.

Two different questions are kept apart:

* **Free flight** starts from the launch and predicts everything. It shows how good a
  forecast would have been.
* **Replay** holds the balloon on its measured track and computes only temperatures. It
  shows how good the thermal model is, without trajectory errors mixed in.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd
from scipy.optimize import least_squares

from . import engine, params, physics
from .config import Balloon, Mission
from .flightdata import KELVIN, SENSORS, SensorLog, Track, flown_part
from .forecast import EARTH_RADIUS, Forecast
from .simulate import Flight, fly, profile, run

ALTITUDE_SIGMA_M = 500.0     # how closely the fit tries to match altitude ...
TEMPERATURE_SIGMA_K = 3.0    # ... and temperature
_COL = {name: i for i, name in enumerate(engine.FIELDS)}


def distance_km(lat1, lon1, lat2, lon2) -> float:
    a, b, c, d = map(np.radians, (lat1, lon1, lat2, lon2))
    h = np.sin((c - a) / 2) ** 2 + np.cos(a) * np.cos(c) * np.sin((d - b) / 2) ** 2
    return float(2 * EARTH_RADIUS / 1000 * np.arcsin(np.sqrt(h)))


def replay(rows: np.ndarray, forecast: Forecast, track: Track, step_s: float = 5.0) -> np.ndarray:
    """Model state along a measured track: ``[row, track point, field]``."""
    out = np.full((len(rows), len(track.time), engine.NF), np.nan)
    lon = forecast.lons[0] + (track.lon - forecast.lons[0]) % 360.0
    engine.follow(rows, forecast.grid, step_s, track.time, track.lat, lon, track.alt, out)
    return out


def implied_internal_temperature(row, track: Track, state: np.ndarray) -> np.ndarray:
    """Internal air temperature (K) that would explain the measured climb, from the balance of forces.

    Independent of the thermal model, but only as good as the mass and working volume given.
    """
    smooth = lambda a: pd.Series(a).rolling(7, center=True, min_periods=1).mean().to_numpy()  # noqa: E731
    climb = np.gradient(smooth(track.alt), track.time)
    t_air, pressure = state[:, _COL["T_air"]], state[:, _COL["pressure"]]
    rho = pressure / (physics.R_AIR * t_air)
    cd = np.where(climb > 0, row["drag_ascent"], row["drag_descent"])
    drag = 0.5 * rho * cd * np.pi / 4 * row["diameter"] ** 2 * climb * np.abs(climb)
    mass = row["envelope_mass"] + row["payload_mass"] + drag / physics.G0
    volume = row["volume_factor"] * np.pi / 6 * row["diameter"] ** 3
    inverse = 1.0 / t_air - mass * physics.R_AIR / (pressure * volume)
    return np.where(inverse > 1 / 600.0, 1.0 / np.maximum(inverse, 1e-6), np.nan)


@dataclass
class Comparison:
    flight: Flight           # free flight
    track: Track             # the flown part of the measured track
    table: pd.DataFrame      # measured and modelled values at the track's times
    temperatures: pd.DataFrame  # model minus measured, by sensor and flight phase
    metrics: pd.DataFrame    # measured and predicted headline numbers


def compare(mission: Mission, track: Track, sensors: SensorLog | None = None,
            balloon: str | None = None, forecast: Forecast | None = None) -> Comparison:
    """Compare one balloon of a mission with what it really did."""
    chosen = next((b for b in mission.balloons if balloon in (None, b.name)), None)
    if chosen is None:
        raise params.ParameterError(f"No balloon called '{balloon}' in the mission.")
    result = run(mission.with_(balloons=[chosen]), forecast, members=0)
    flight, forecast = result.nominal[chosen.name], result.forecast
    flown = flown_part(track)
    row = mission.base(chosen)
    state = replay(row, forecast, flown)[0]
    readings = {**track.sensors.readings, **(sensors.readings if sensors else {})}

    data = {
        "time": pd.to_datetime(flown.time, unit="s", utc=True), "lat": flown.lat, "lon": flown.lon, "altitude_m": flown.alt,
        "model_altitude_m": np.interp(flown.time, flight.time, flight["alt"], right=np.nan),
    }
    for sensor in SENSORS:
        data[f"model_{sensor}_C"] = state[:, _COL[sensor]] - KELVIN
        if sensor in readings:
            data[f"{sensor}_C"] = np.interp(flown.time, *readings[sensor], left=np.nan, right=np.nan) - KELVIN
    data["implied_T_internal_C"] = implied_internal_temperature(row[0], flown, state) - KELVIN
    table = pd.DataFrame(data)
    return Comparison(flight, flown, table, _temperature_errors(table, flown), _metrics(flight, flown))


def _phases(track: Track) -> np.ndarray:
    shape = profile(track.time, track.alt)
    phase = np.full(len(track.time), "float", dtype=object)
    phase[track.time < (shape["float_start"] or np.inf)] = "ascent"
    phase[track.time > (shape["descent_start"] or np.inf)] = "descent"
    return phase


def _temperature_errors(table: pd.DataFrame, track: Track) -> pd.DataFrame:
    phase, rows = _phases(track), []
    for sensor in SENSORS:
        if f"{sensor}_C" not in table:
            continue
        error = (table[f"model_{sensor}_C"] - table[f"{sensor}_C"]).to_numpy()
        for name in ("ascent", "float", "descent", "all"):
            e = error[(phase == name) | (name == "all")]
            e = e[np.isfinite(e)]
            if len(e):
                rows.append({"sensor": sensor, "phase": name, "mean_error_C": e.mean(),
                             "rms_error_C": np.sqrt((e ** 2).mean()), "points": len(e)})
    return pd.DataFrame(rows, columns=["sensor", "phase", "mean_error_C", "rms_error_C", "points"])


def _metrics(flight: Flight, track: Track) -> pd.DataFrame:
    real, model = profile(track.time, track.alt), profile(flight.time, flight["alt"])
    rows = [(label, real[key], model[key]) for label, key in (
        ("ascent rate (m/s)", "ascent_rate"), ("float altitude (m)", "float_alt"), ("descent rate (m/s)", "descent_rate"))]
    if real["descent_start"] and model["descent_start"]:
        rows.append(("descent start (min after measured)", 0.0, (model["descent_start"] - real["descent_start"]) / 60))
    if flight.landing and real["descent_start"]:
        rows.append(("landing time (min after last fix)", 0.0, (flight.landing["time"] - track.time[-1]) / 60))
        rows.append(("landing distance (km from last fix)", 0.0, distance_km(
            track.lat[-1], track.lon[-1], flight.landing["lat"], flight.landing["lon"])))
    return pd.DataFrame(rows, columns=["quantity", "measured", "model"])


# ---------------------------------------------------------------------- tuning


@dataclass
class Case:
    """One real flight to tune against."""

    mission: Mission
    balloon: Balloon
    track: Track
    sensors: SensorLog
    forecast: Forecast


@dataclass
class Fit:
    names: list[str]
    before: np.ndarray
    after: np.ndarray
    uncertainty: np.ndarray
    rms_before: float
    rms_after: float

    def table(self) -> pd.DataFrame:
        return pd.DataFrame({"parameter": self.names, "before": self.before, "after": self.after,
                             "uncertainty": self.uncertainty})

    def toml(self) -> str:
        return "[parameters]\n" + "\n".join(f"{n} = {v:.4g}" for n, v in zip(self.names, self.after)) + "\n"


def fit(cases: list[Case], names: list[str], prior: float = 0.3) -> Fit:
    """Adjust ``names`` so that simulated altitude and temperatures match the measured ones.

    ``prior`` is how far, as a fraction, each value may comfortably move from where it
    starts. It keeps parameters the data cannot tell apart from running off to extremes.
    """
    specs = [params.BY_NAME[params.check_name(n)] for n in names]
    if not specs:
        raise params.ParameterError("Name at least one parameter to tune.")
    start = np.array([float(cases[0].mission.base(cases[0].balloon)[n][0]) for n in names])
    low, high = np.array([s.low for s in specs]), np.array([s.high for s in specs])
    width = np.maximum(prior * np.abs(start), 1e-3 * (high - low))
    step = np.where(start + 0.05 * width > high, -0.05, 0.05) * width
    flown = [flown_part(c.track) for c in cases]

    def misfit(trials: np.ndarray) -> np.ndarray:
        """Scaled residuals ``[trial, residual]`` of all flights, one trial per row of values."""
        parts = []
        for case, track in zip(cases, flown):
            rows = np.repeat(case.mission.base(case.balloon), len(trials))
            for j, name in enumerate(names):
                rows[name] = trials[:, j]
            parts.append(_altitude_residuals(case, track, rows))
            parts.extend(_temperature_residuals(case, track, rows))
        return np.concatenate(parts, axis=1)

    def residuals(x):
        return np.append(misfit(x[None])[0], (x - start) / width)

    def jacobian(x):  # one batch of flights instead of one run per parameter
        r = misfit(np.vstack([x, x + np.diag(step)]))
        return np.vstack([((r[1:] - r[0]) / step[:, None]).T, np.diag(1 / width)])

    solution = least_squares(residuals, np.clip(start, low + 1e-9, high - 1e-9), jacobian,
                             bounds=(low, high), x_scale=width, loss="soft_l1", max_nfev=30)
    rms = lambda x: float(np.sqrt((misfit(x[None]) ** 2).mean()))  # noqa: E731
    covariance = np.linalg.inv(solution.jac.T @ solution.jac)
    after = rms(solution.x)
    return Fit(list(names), start, solution.x, np.sqrt(np.diag(covariance)) * max(after, 1.0), rms(start), after)


def _thin(count: int, wanted: int = 200) -> np.ndarray:
    """Evenly spread indices, so that a dense log does not outweigh a sparse one."""
    return np.unique(np.linspace(0, count - 1, min(count, wanted)).astype(int))


def _altitude_residuals(case: Case, track: Track, rows: np.ndarray) -> np.ndarray:
    hours = min((track.time[-1] - case.balloon.launch) / 3600 + 1.0, case.mission.hours)
    every = 120.0
    samples, landing, _ = fly(rows, case.forecast, hours, 10.0, every)
    clock = case.balloon.launch + every * np.arange(samples.shape[1])
    use = _thin(len(track.time))
    out = np.empty((len(rows), len(use)))
    for i, alt in enumerate(samples[:, :, _COL["alt"]]):
        good = np.isfinite(alt)
        ended = landing[i, 3] if np.isfinite(landing[i, 3]) else alt[good][-1]
        out[i] = np.interp(track.time[use], clock[good], alt[good], right=ended) - track.alt[use]
    return out / ALTITUDE_SIGMA_M / np.sqrt(len(use) / 50)


def _temperature_residuals(case: Case, track: Track, rows: np.ndarray) -> list[np.ndarray]:
    readings = {**case.track.sensors.readings, **case.sensors.readings}
    if not readings:
        return []
    state, parts = replay(rows, case.forecast, track, 10.0), []
    for sensor, (when, value) in readings.items():
        inside = np.flatnonzero((when >= track.time[0]) & (when <= track.time[-1]))
        if len(inside):
            use = inside[_thin(len(inside))]
            model = np.stack([np.interp(when[use], track.time, s) for s in state[:, :, _COL[sensor]]])
            parts.append((model - value[use]) / TEMPERATURE_SIGMA_K / np.sqrt(len(use) / 50))
    return parts
