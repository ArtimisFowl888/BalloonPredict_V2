"""Predict the rest of a flight from what the balloon has done so far.

``predict`` starts at the balloon's last reported position and uses the track in three ways:

* **Balloon.** Candidate balloons that differ as much as real ones do are flown from the launch.
  Those that climbed and floated like the real one count most in the rest of the prediction.
* **Wind.** The balloon drifts with the air, so its track shows how wrong the forecast wind is where
  it is now. That correction fades with time and height (``physics.remembered_wind``).
* **Temperatures** at the start come from the heat model run along the last hour of the track.

``docs/validation.md`` shows how much each hour of tracking improves the landing prediction.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from . import engine, physics
from .compare import replay
from .config import Balloon, Mission, Spread
from .flightdata import SensorLog, Track, believable, takeoff_time
from .forecast import EARTH_RADIUS, Forecast, ForecastError, iso
from .params import ParameterError
from .simulate import MEMBER_OUTPUT_S, Result, collect, fly, run

CANDIDATES = 1000            # balloons flown from the launch to find the ones that match
MATCH_M = 400.0              # how closely a candidate should follow the real height ...
MATCH_HOURS = 1.0            # ... and for how long a mismatch tends to last, so that an hour counts as one observation
FEWEST = 100                 # never rest the prediction on fewer candidates than this
WIND_WINDOW_S = 600.0        # the drift is measured over this long
CLIMB_WINDOW_S = 240.0
PHASE_WINDOW_S = 900.0       # floating balloons bob up and down within a few minutes
RECENT_S = 3600.0            # by then the balloon has forgotten what temperature it had
AIRBORNE_M = 150.0           # higher than this above the launch site is flying, not a GPS error
STARTED_ALOFT_M = 500.0      # a track that begins higher than this has missed the launch
UNKNOWN_LAUNCH = Spread(half=1800.0)
NEW_FLIGHT_S = 6 * 3600.0    # a longer silence separates two flights of the same tracker
FILLING_S = 2700.0           # how long an envelope may sink after its tow balloon has burst
COLLAPSED = 1.3              # sinking this many times faster than a whole balloon can
_COL = {name: i for i, name in enumerate(engine.FIELDS)}

WAITING, CLIMBING, FLOATING, SINKING, FALLING, DOWN = "waiting", "climbing", "floating", "sinking", "falling", "down"


@dataclass
class Update:
    """What is known about one balloon after its last report."""

    balloon: str
    phase: str
    track: Track                 # this flight only, without impossible fixes
    launch: float                # when it took off, or is expected to
    result: Result | None        # the rest of the flight; None once the balloon is down
    climb: float = 0.0           # m/s
    drift: tuple[float, float] | None = None       # m/s to the east and north; None while too few fixes are in
    wind_error: tuple[float, float] | None = None  # the part of the drift that the forecast did not have
    mismatch: float | None = None  # typical height difference in the last hour, m, between model and track

    @property
    def last(self) -> dict:
        t = self.track
        return {"time": float(t.time[-1]), "lat": float(t.lat[-1]), "lon": float(t.lon[-1]), "alt": float(t.alt[-1])}


def tidy(track: Track) -> Track:
    """The newest flight in a log that may hold several, in order and without impossible fixes."""
    order = np.unique(track.time, return_index=True)[1]
    t = track.time[order]
    breaks = np.flatnonzero(np.diff(t) > NEW_FLIGHT_S)
    order = order[breaks[-1] + 1 if len(breaks) else 0:]
    order = order[np.isfinite(track.alt[order])]
    order = order[believable(track.time[order], track.alt[order])]
    return Track(*(a[order] for a in (track.time, track.lat, track.lon, track.alt)), track.sensors)


def predict(mission: Mission, name: str, track: Track, forecast: Forecast, members: int | None = None) -> Update:
    """Where the balloon ``name`` goes from the end of ``track``, with ``members`` flights around it."""
    balloon = next((b for b in mission.balloons if b.name == name), None)
    if balloon is None:
        raise ParameterError(f"No balloon called '{name}' in the mission.")
    members = mission.members if members is None else members
    track = tidy(track)
    if not len(track.time):
        return _before_launch(mission, balloon, track, balloon.launch, forecast, members)
    now = float(track.time[-1])
    aloft = track.alt[0] > balloon.elevation + STARTED_ALOFT_M
    ground = balloon.elevation if aloft else float(np.median(track.alt[:3]))
    if not aloft and track.alt.max() < ground + AIRBORNE_M:
        return _before_launch(mission, balloon, track, now, forecast, members)

    climb = _slope(track, track.alt, CLIMB_WINDOW_S)
    if aloft:  # the launch was not heard, so take the planned one, though it cannot be later than the first report
        balloon = replace(balloon, launch=min(balloon.launch, float(track.time[0]) - 60.0))
    else:
        at = int(np.searchsorted(track.time, takeoff_time(track)))
        balloon = replace(balloon, launch=float(track.time[at]), lat=float(track.lat[at]), lon=float(track.lon[at]), elevation=ground)
    _check_covers(forecast, track)
    drift, wind_error = _wind(track, forecast)
    update = Update(name, _phase(track), track, balloon.launch, None, climb, drift, wind_error)
    if _is_down(track, forecast, balloon, climb):
        update.phase = DOWN
        return update

    alone = mission.with_(balloons=[balloon], spread={**mission.spread, "launch_time": UNKNOWN_LAUNCH if aloft else Spread()})
    rows, update.mismatch = _matching(alone, track, forecast, members)
    starts, state = _starts(rows, track, forecast, climb, wind_error)
    if _has_collapsed(rows[0], track, state, climb):
        update.phase = FALLING
        _let_fall(rows, state, climb)
    nominal, flown = rows[:1], rows[1:]
    nominal["wind_error"] = nominal["wind_error_low"] = 0.0
    alone = alone.with_(members=members)
    first = collect([name], nominal, forecast, mission, mission.output_s, starts[:1])
    rest = collect([name] * members, flown, forecast, mission, max(mission.output_s, MEMBER_OUTPUT_S), starts[1:]) if members else []
    update.result = Result(alone, forecast, {name: first[0]}, {name: rest})
    return update


def _before_launch(mission, balloon, track, now, forecast, members) -> Update:
    """Still on the ground: the plan, moved to now if its time has passed."""
    balloon = replace(balloon, launch=max(balloon.launch, now))
    result = run(mission.with_(balloons=[balloon]), forecast, members)
    return Update(balloon.name, WAITING, track, balloon.launch, result)


def _check_covers(forecast: Forecast, track: Track):
    lat, lon, now = float(track.lat[-1]), forecast.wrap_lon(float(track.lon[-1])), float(track.time[-1])
    if not (forecast.lats[0] < lat < forecast.lats[-1] and forecast.lons[0] < lon < forecast.lons[-1]):
        raise ForecastError(f"The balloon is at {lat:.2f}, {track.lon[-1]:.2f}, outside the forecast area. Download a forecast around it.")
    if not forecast.times[0] <= track.time[0] <= now < forecast.times[-1]:
        raise ForecastError(f"The forecast covers {iso(forecast.times[0])} to {iso(forecast.times[-1])}, but the balloon reported "
                            f"from {iso(track.time[0])} to {iso(now)}. Choose or download another forecast.")


# ------------------------------------------------------------------- what the track says


def _slope(track: Track, values: np.ndarray, window: float) -> float:
    """Change per second over the last ``window`` seconds, from a straight line through at least three fixes."""
    near = track.time >= track.time[-1] - window
    near[-3:] = True
    t = track.time[near] - track.time[-1]
    return float(np.polyfit(t, values[near], 1)[0]) if len(t) > 1 else 0.0


def _wind(track: Track, forecast: Forecast):
    """(drift, drift minus forecast wind) in m/s east and north, or two Nones when the fixes are too few."""
    near = np.flatnonzero(track.time >= track.time[-1] - WIND_WINDOW_S)
    if len(near) < 3 or track.time[-1] - track.time[near[0]] < 0.2 * WIND_WINDOW_S:
        return None, None
    lon = np.unwrap(track.lon, period=360.0)
    north = math.radians(_slope(track, track.lat, WIND_WINDOW_S)) * EARTH_RADIUS
    east = math.radians(_slope(track, lon, WIND_WINDOW_S)) * EARTH_RADIUS * math.cos(math.radians(track.lat[-1]))
    grid = forecast.grid
    expected = np.mean([engine.weather(grid, track.time[i], track.lat[i], forecast.wrap_lon(lon[i]), track.alt[i], 0, 0)[:2]
                        for i in near], axis=0)
    return (east, north), (east - float(expected[0]), north - float(expected[1]))


def _phase(track: Track) -> str:
    climb = _slope(track, track.alt, PHASE_WINDOW_S)
    if climb > 0.5:
        return CLIMBING
    return SINKING if climb < -1.0 else FLOATING


def _is_down(track: Track, forecast: Forecast, balloon: Balloon, climb: float) -> bool:
    """Near the ground and still, after a flight."""
    lat, lon = float(track.lat[-1]), forecast.wrap_lon(float(track.lon[-1]))
    ground = engine.terrain(forecast.grid, lat, lon) if forecast.orog is not None else balloon.elevation
    been_up = track.alt.max() > max(ground, balloon.elevation) + 1000.0
    return bool(been_up and track.alt[-1] < ground + 400.0 and abs(climb) < 0.3)


def _towed(rows: np.ndarray, track: Track, climb: float) -> np.ndarray:
    """Which rows still hang below their tow balloon: rising like it, and lower than where it bursts."""
    rising = climb > 0.5 * rows["tow_speed"]
    return rising & (rows["tow_altitude"] > track.alt.max()) & (track.alt[-1] > track.alt.max() - 300.0)


def _has_collapsed(row, track: Track, state: np.ndarray, climb: float) -> bool:
    """Whether it sinks faster than an intact envelope could, even one with no lift left."""
    top = int(np.argmax(track.alt))
    if row["tow_altitude"] > 0 and track.time[-1] - track.time[top] < FILLING_S:
        return False
    limit = math.sqrt(_drag_of_free_fall(row, state[0], 1.0) / row["drag_descent"])
    return climb < -COLLAPSED * limit


def _drag_of_free_fall(row, state: np.ndarray, speed) -> float:
    """The drag coefficient with which the bare weight of the balloon falls at ``speed``."""
    density = state[_COL["pressure"]] / (physics.R_AIR * state[_COL["T_air"]])
    weight = (row["envelope_mass"] + row["payload_mass"]) * physics.G0
    return weight / (0.5 * density * 0.25 * math.pi * row["diameter"] ** 2 * speed ** 2)


def _let_fall(rows: np.ndarray, state: np.ndarray, climb: float):
    """Turn the rows into balloons without lift that fall as fast as this one does, and slower in denser air."""
    rows["drag_descent"] *= _drag_of_free_fall(rows[0], state[0], climb) / rows["drag_descent"][0]
    rows["volume_factor"], rows["helium_lift"] = 0.02, 0.0


# ------------------------------------------------------------------- balloons like this one


def _matching(mission: Mission, track: Track, forecast: Forecast, members: int) -> tuple[np.ndarray, float]:
    """The most likely balloon and ``members`` likely ones, judged by the heights flown so far, and how far off they still are."""
    balloon = mission.balloons[0]
    rows, spread = mission.rows(CANDIDATES)[1:], list(mission.spread)
    every = 120.0
    samples, _, _ = fly(rows, forecast, (track.time[-1] - balloon.launch) / 3600.0 + 2 * every / 3600.0, 20.0, every, mission.seed)
    clock = balloon.launch + every * np.arange(samples.shape[1])
    seen = (clock >= track.time[0]) & (clock <= track.time[-1])
    height = np.nan_to_num(samples[:, seen, _COL["alt"]], nan=balloon.elevation)
    off = height - np.interp(clock[seen], track.time, track.alt)
    weight = _weights(-0.5 * np.sum(off ** 2, axis=1) / MATCH_M ** 2 * every / (3600.0 * MATCH_HOURS))

    likely = mission.base(balloon)
    for name in spread:
        likely[name] = weight @ rows[name]
    picked = np.searchsorted(np.cumsum(weight), (np.arange(members) + 0.5) / max(members, 1) * weight.sum())
    lately = clock[seen] > track.time[-1] - RECENT_S
    mismatch = float(np.sqrt(weight @ np.mean(off[:, lately] ** 2, axis=1))) if lately.any() else 0.0
    return np.concatenate([likely, rows[np.minimum(picked, CANDIDATES - 1)]]), mismatch


def _weights(log_likelihood: np.ndarray) -> np.ndarray:
    """Weights that add up to 1, evened out just enough that at least ``FEWEST`` candidates share them."""
    relative = log_likelihood - log_likelihood.max()

    def share(strength):
        w = np.exp(strength * relative)
        return w / w.sum()

    low, high = 0.0, 1.0
    if 1.0 / np.sum(share(high) ** 2) < FEWEST:
        for _ in range(30):
            middle = 0.5 * (low + high)
            low, high = (low, middle) if 1.0 / np.sum(share(middle) ** 2) < FEWEST else (middle, high)
        return share(low)
    return share(high)


def _starts(rows: np.ndarray, track: Track, forecast: Forecast, climb: float, wind_error) -> tuple[np.ndarray, np.ndarray]:
    """Where each row's flight goes on from, and the model's state there."""
    recent = track.time >= track.time[-1] - RECENT_S
    recent[-2:] = True
    t, lat, lon, alt = (a[recent] for a in (track.time, track.lat, track.lon, track.alt))
    if len(t) == 1:  # the first report: assume it has been here for a while
        t, lat, lon, alt = np.append(t - RECENT_S, t), lat.repeat(2), lon.repeat(2), alt.repeat(2)
    ground = float(rows["launch_elevation"][0])
    state = replay(rows, forecast, Track(t, lat, lon, alt, SensorLog()), ground=ground)[:, -1]
    starts = np.zeros(len(rows), engine.START)
    starts["time"], starts["lat"], starts["lon"], starts["alt"], starts["climb"] = t[-1], lat[-1], lon[-1], alt[-1], climb
    starts["T_surface"], starts["T_internal"] = state[:, _COL["T_surface"]], state[:, _COL["T_internal"]]
    starts["wind_u"], starts["wind_v"] = wind_error or (math.nan, math.nan)
    starts["towed"] = _towed(rows, track, climb)
    return starts, state
