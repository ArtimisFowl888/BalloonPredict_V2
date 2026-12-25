"""Read what a real flight recorded: GPS tracks and temperature logs.

Understands aprs.fi exports as they come, and any CSV with a time column. Temperature
columns are found by name (``T_internal_C``, ``T_surface_K``, ...) or named by the user::

    read_track("log.csv", columns={"T_internal": "TC3", "T_surface": "TC1"})
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

KELVIN = 273.15
# What a sensor can be compared with; see simulate.Flight.table for the model side.
SENSORS = ("T_internal", "T_surface", "T_skin_hot", "T_skin_cool", "T_air")
_ALIASES = {
    "time": ("time", "timestamp", "datetime", "utc", "time_utc"),
    "lat": ("lat", "latitude"),
    "lon": ("lon", "lng", "longitude"),
    "alt": ("altitude", "alt", "altitude_m", "elevation"),
}


class FlightDataError(ValueError):
    """A flight log that cannot be used as given."""


@dataclass
class SensorLog:
    """Temperatures in kelvin against epoch seconds, one entry per sensor."""

    readings: dict[str, tuple[np.ndarray, np.ndarray]] = field(default_factory=dict)


@dataclass
class Track:
    time: np.ndarray  # epoch seconds
    lat: np.ndarray
    lon: np.ndarray
    alt: np.ndarray   # metres
    sensors: SensorLog

    def between(self, start: float, end: float) -> "Track":
        keep = (self.time >= start) & (self.time <= end)
        return Track(self.time[keep], self.lat[keep], self.lon[keep], self.alt[keep], self.sensors)


def _read(source, columns: dict[str, str] | None) -> tuple[pd.DataFrame, dict[str, str]]:
    """The table sorted by time (as ``_t``, epoch seconds) and the column used for each quantity."""
    table = pd.read_csv(source, skipinitialspace=True)
    found = {c.strip().lower(): c for c in table.columns}
    names = {key: next((found[a] for a in options if a in found), None) for key, options in _ALIASES.items()}
    for sensor in SENSORS:
        names[sensor] = next((found[f"{sensor}_{u}".lower()] for u in "ckf" if f"{sensor}_{u}".lower() in found), None)
    for key, column in (columns or {}).items():
        if key not in names:
            raise FlightDataError(f"'{key}' is not something to read. Use one of: {', '.join(names)}.")
        if column not in table.columns:
            raise FlightDataError(f"There is no column '{column}'. The file has: {', '.join(table.columns)}.")
        names[key] = column
    if names["time"] is None:
        raise FlightDataError(f"No time column found. The file has: {', '.join(table.columns)}.")
    stamps = table[names["time"]]
    if pd.api.types.is_numeric_dtype(stamps):
        table["_t"] = stamps.astype(float)
    else:
        when = pd.to_datetime(stamps, format="mixed", utc=True, errors="coerce")
        table["_t"] = (when - pd.Timestamp(0, tz="UTC")).dt.total_seconds()
    table = table.dropna(subset=["_t"]).sort_values("_t").drop_duplicates("_t")
    if table.empty:
        raise FlightDataError("No readable times in the file.")
    return table, names


def _kelvin(values: pd.Series, column: str) -> np.ndarray:
    values = pd.to_numeric(values, errors="coerce").to_numpy(float)
    if column.lower().endswith("_f"):
        return (values - 32) / 1.8 + KELVIN
    # Celsius unless the name or the size of the numbers says kelvin.
    return values if column.lower().endswith("_k") or np.nanmedian(values) > 150 else values + KELVIN


def _sensors(table: pd.DataFrame, names: dict[str, str]) -> SensorLog:
    log = SensorLog()
    for sensor in SENSORS:
        if names[sensor]:
            values = _kelvin(table[names[sensor]], names[sensor])
            good = np.isfinite(values)
            if good.any():
                log.readings[sensor] = (table["_t"].to_numpy()[good], values[good])
    return log


def read_track(source, columns: dict[str, str] | None = None) -> Track:
    """GPS track, plus any temperatures in the same file. Impossible altitude jumps are dropped."""
    table, names = _read(source, columns)
    missing = [k for k in ("lat", "lon", "alt") if names[k] is None]
    if missing:
        raise FlightDataError(f"No column found for {', '.join(missing)}. The file has: {', '.join(table.columns[:-1])}.")
    gps = table[["_t", names["lat"], names["lon"], names["alt"]]].apply(pd.to_numeric, errors="coerce").dropna()
    t, lat, lon, alt = gps.to_numpy(float).T
    if len(t) >= 5:
        # A bad fix stands far from the median of its neighbours.
        middle = pd.Series(alt).rolling(5, center=True, min_periods=3).median().to_numpy()
        good = np.abs(alt - middle) < 3000
        t, lat, lon, alt = t[good], lat[good], lon[good], alt[good]
    if len(t) < 2:
        raise FlightDataError("The track has fewer than two usable positions.")
    return Track(t, lat, lon, alt, _sensors(table, names))


def read_sensors(source, columns: dict[str, str] | None = None) -> SensorLog:
    """Temperatures from a logger file that has times but no positions."""
    log = _sensors(*_read(source, columns))
    if not log.readings:
        raise FlightDataError(
            f"No temperature columns found. Name them {', '.join(s + '_C' for s in SENSORS)}, or say which is which."
        )
    return log


def takeoff_time(track: Track, rise: float = 50.0) -> float:
    """When the balloon left the ground: the last point before it was ``rise`` metres up for good."""
    above = track.alt > np.median(track.alt[:3]) + rise
    peak = int(np.argmax(track.alt))
    below = np.flatnonzero(~above[:peak])
    return float(track.time[below[-1]] if len(below) else track.time[0])


def flown_part(track: Track) -> Track:
    """The track from take-off until it stops losing height."""
    start = takeoff_time(track)
    peak = int(np.argmax(track.alt))
    down = track.alt[peak:]
    settled = peak + int(np.argmax(down <= down.min() + 30.0))
    return track.between(start, track.time[settled])
