"""Run a mission and look at the result."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

from . import engine
from .config import Mission
from .forecast import EARTH_RADIUS, Forecast, ForecastError, iso
from .params import DTYPE, make

MEMBER_OUTPUT_S = 300.0  # Monte Carlo members are recorded this often, to save memory
KELVIN = 273.15
_COL = {name: i for i, name in enumerate(engine.FIELDS)}


@dataclass
class Flight:
    """One simulated flight, sampled at a fixed interval from launch until it ended."""

    name: str
    launch: float
    interval: float
    samples: np.ndarray            # [time, field], see engine.FIELDS; SI units
    status: int
    landing: dict | None           # time, lat, lon, alt, speed
    parameters: np.ndarray

    def __post_init__(self):
        self.samples = self.samples[np.isfinite(self.samples[:, _COL["alt"]])]

    @property
    def time(self) -> np.ndarray:
        return self.launch + self.interval * np.arange(len(self.samples))

    def __getitem__(self, field: str) -> np.ndarray:
        return self.samples[:, _COL[field]]

    @property
    def top(self) -> float:
        """Highest altitude; the launch site for a flight that ended before its first sample."""
        return float(self["alt"].max(initial=self.parameters["launch_elevation"]))

    def table(self) -> pd.DataFrame:
        """Everything a flight log would hold, with temperatures in Celsius."""
        return pd.DataFrame({
            "time": pd.to_datetime(self.time, unit="s", utc=True),
            "lat": self["lat"], "lon": self["lon"], "altitude_m": self["alt"], "climb_mps": self["climb"],
            "T_surface_C": self["T_surface"] - KELVIN,
            "T_skin_hot_C": self["T_skin_hot"] - KELVIN,
            "T_skin_cool_C": self["T_skin_cool"] - KELVIN,
            "T_internal_C": self["T_internal"] - KELVIN,
            "T_air_C": self["T_air"] - KELVIN,
            "pressure_hPa": self["pressure"] / 100, "wind_u_mps": self["wind_u"], "wind_v_mps": self["wind_v"],
            "sun_absorbed_W": self["q_sun"], "infrared_absorbed_W": self["q_ir_in"],
            "infrared_emitted_W": self["q_ir_out"], "heat_to_atmosphere_W": self["q_air"],
            "heat_to_internal_air_W": self["q_internal"], "net_lift_N": self["net_lift"],
        })

    def summary(self) -> dict:
        out = {"name": self.name, "status": engine.STATUS_TEXT[self.status], **profile(self.time, self["alt"])}
        out["landing"] = None if self.landing is None else {**self.landing, "time": iso(self.landing["time"])}
        floating = (self.time > (out["float_start"] or np.inf)) & (self.time < (out["descent_start"] or np.inf))
        for key in ("T_surface", "T_internal", "T_air"):
            out[f"float_{key}_C"] = float(self[key][floating].mean() - KELVIN) if floating.any() else None
        for key in ("float_start", "descent_start"):
            out[key] = iso(out[key]) if out[key] else None
        return out


def profile(time: np.ndarray, alt: np.ndarray) -> dict:
    """Ascent rate, float altitude and descent rate, defined the same way for a model run or a real track."""
    none = dict.fromkeys(("max_alt", "float_alt", "ascent_rate", "descent_rate", "float_start", "descent_start"))
    if len(alt) < 5 or np.max(alt) < alt[0] + 500:
        return none
    top = float(np.max(alt))
    near_top = np.flatnonzero(alt > alt[0] + 0.9 * (top - alt[0]))
    float_alt = float(np.median(alt[near_top]))
    start = int(np.argmax(alt > alt[0] + 0.95 * (float_alt - alt[0])))
    lifted = max(int(np.argmax(alt > alt[0] + 50)) - 1, 0)
    end = int(near_top[-1])
    out = {
        **none, "max_alt": top, "float_alt": float_alt, "float_start": float(time[start]),
        "ascent_rate": float((alt[start] - alt[lifted]) / max(time[start] - time[lifted], 1.0)),
    }
    if end < len(alt) - 1 and alt[-1] < alt[0] + 0.5 * (top - alt[0]):
        out["descent_start"] = float(time[end])
        out["descent_rate"] = float((alt[end] - alt[-1]) / (time[-1] - time[end]))
    return out


@dataclass
class Result:
    mission: Mission
    forecast: Forecast
    nominal: dict[str, Flight]
    members: dict[str, list[Flight]]

    def landing_area(self, name: str) -> dict:
        """Where and when the Monte Carlo members of one balloon came down."""
        flights = self.members.get(name, [])
        down = [f.landing for f in flights if f.landing]
        out = {"members": len(flights), "landed": len(down), "status": {}, "points": [], "ellipses": {}}
        for f in flights:
            text = engine.STATUS_TEXT[f.status]
            out["status"][text] = out["status"].get(text, 0) + 1
        if not down:
            return out
        lat, lon, when = (np.array([d[k] for d in down]) for k in ("lat", "lon", "time"))
        lon = lon[0] + _wrap(lon - lon[0])  # keeps landings either side of the date line together
        out["points"] = np.column_stack([lat, lon]).round(5).tolist()
        out["center"] = [float(lat.mean()), float(lon.mean())]
        out["time"] = dict(zip(("p10", "p50", "p90"), map(iso, np.percentile(when, (10, 50, 90)))))
        out["float_alt"] = dict(zip(("p10", "p50", "p90"), np.percentile(
            [profile(f.time, f["alt"])["float_alt"] or f.top for f in flights], (10, 50, 90)).round(0).tolist()))
        if len(down) >= 10:
            out["ellipses"] = {str(p): landing_ellipse(lat, lon, p / 100) for p in (50, 90)}
        return out


def _wrap(lon):
    """Degrees east in -180..180."""
    return (lon + 180.0) % 360.0 - 180.0


def landing_ellipse(lat, lon, probability: float, points: int = 60) -> list[list[float]]:
    """Outline ``[[lat, lon], ...]`` that should hold this share of landings, treating them as bivariate normal."""
    km = np.radians(1.0) * EARTH_RADIUS / 1000
    scale = km * np.cos(np.radians(np.mean(lat)))
    xy = np.stack([(lon - np.mean(lon)) * scale, (lat - np.mean(lat)) * km])
    values, vectors = np.linalg.eigh(np.cov(xy))
    radius = np.sqrt(-2.0 * np.log(1.0 - probability) * np.maximum(values, 0.0))
    angle = np.linspace(0, 2 * np.pi, points)
    x, y = vectors @ (radius[:, None] * np.stack([np.cos(angle), np.sin(angle)]))
    return np.column_stack([np.mean(lat) + y / km, np.mean(lon) + x / scale]).round(5).tolist()


@lru_cache(maxsize=4)
def _cached_forecast(path: str, modified: float) -> Forecast:
    return Forecast.load(path)


def load_forecast(path) -> Forecast:
    """Load a forecast file, reusing it while it has not changed."""
    path = Path(path)
    if not path.is_file():
        raise ForecastError(f"Forecast file not found: {path}. Run 'shab download' first.")
    return _cached_forecast(str(path.resolve()), path.stat().st_mtime)


def fly(rows: np.ndarray, forecast: Forecast, hours: float, step_s: float = 5.0, output_s: float = 60.0, seed: int = 0,
        starts: np.ndarray | None = None):
    """Fly raw parameter rows. Returns (samples [row, time, field], landing [row, 5], status [row]).

    ``starts`` (``engine.START``, one per row) begins the flights in the air instead of at their launch.
    """
    rows = rows.copy()
    starts = np.full(len(rows), np.nan, engine.START) if starts is None else starts.copy()
    for table, name in ((rows, "launch_lon"), (starts, "lon")):
        table[name] = forecast.lons[0] + (table[name] - forecast.lons[0]) % 360.0
    stride = max(int(round(output_s / step_s)), 1)
    samples = np.full((len(rows), int(hours * 3600 / step_s) // stride + 1, engine.NF), np.nan, np.float64)
    landing = np.full((len(rows), 5), np.nan)
    status = np.zeros(len(rows), np.int64)
    seeds = np.random.SeedSequence(seed).generate_state(len(rows)).astype(np.int64)
    with engine.LOCK:
        engine.fly(rows, starts, forecast.grid, float(step_s), hours * 3600.0, stride * step_s, seeds, samples, landing, status)
    for lon in (samples[..., _COL["lon"]], landing[:, 2]):
        lon[:] = _wrap(lon)
    return samples, landing, status


def collect(names, rows, forecast: Forecast, mission: Mission, every: float, starts: np.ndarray | None = None) -> list[Flight]:
    """Fly the rows with the mission's settings and record them about every ``every`` seconds."""
    samples, landing, status = fly(rows, forecast, mission.hours, mission.step_s, every, mission.seed, starts)
    interval = max(round(every / mission.step_s), 1) * mission.step_s
    begin = rows["launch_time"] if starts is None else starts["time"]
    return [
        Flight(name, float(begin[i]), interval, samples[i], int(status[i]),
               dict(zip(engine.LANDING_FIELDS, map(float, landing[i]))) if status[i] == engine.LANDED else None, rows[i])
        for i, name in enumerate(names)
    ]


def run(mission: Mission, forecast: Forecast | None = None, members: int | None = None) -> Result:
    """Fly every balloon once as planned and, if ``members`` > 0, that many times with uncertainty."""
    forecast = forecast or load_forecast(mission.forecast_file)
    for b in mission.balloons:
        try:
            forecast.check_covers(b.lat, b.lon, b.launch)
        except ForecastError as exc:
            raise ForecastError(f"{b.name}: {exc}") from None
    members = mission.members if members is None else members
    rows = mission.rows(members).reshape(len(mission.balloons), 1 + members)
    names = [b.name for b in mission.balloons]

    nominal = collect(names, rows[:, 0], forecast, mission, mission.output_s)
    result = Result(mission, forecast, dict(zip(names, nominal)), {name: [] for name in names})
    if members:
        flown = collect(np.repeat(names, members), rows[:, 1:].reshape(-1), forecast, mission, max(mission.output_s, MEMBER_OUTPUT_S))
        for i, name in enumerate(names):
            result.members[name] = flown[i * members:(i + 1) * members]
    return result


def warm_up():
    """Compile the kernels (a few seconds the first time; cached on disk after that)."""
    fly(make({"launch_time": 1718971200.0, "launch_lat": 35.0, "launch_lon": -106.0}).astype(DTYPE), Forecast.uniform(hours=6), 0.1)
