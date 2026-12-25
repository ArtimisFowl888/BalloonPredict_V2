"""Read a mission file: which balloons, what physics, how much uncertainty.

A mission is one TOML file (see ``examples/``)::

    [forecast]
    file = "forecasts/gfs.nc"

    [simulation]        # hours, step_s, output_s
    [parameters]        # any name from `shab params`; applies to every balloon
    [monte_carlo]       # members, seed
    [monte_carlo.spread]    # uncertainty of any parameter, on top of DEFAULT_SPREAD
    [[balloon]]         # one block per balloon: name, launch, lat, lon, elevation, overrides

Unknown names are errors, so a typo cannot silently leave a default in place.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field, replace
from importlib import resources
from pathlib import Path

import numpy as np

from . import params
from .forecast import iso, to_epoch
from .params import ParameterError, number

PRESETS = ("shab", "earthshab")
_BALLOON_KEYS = {"name", "launch", "lat", "lon", "elevation", "color"}


@dataclass
class Spread:
    """How uncertain a parameter is: normal with ``std``, or uniform over plus or minus ``half``."""

    std: float = 0.0
    half: float = 0.0

    def draw(self, rng: np.random.Generator, n: int) -> np.ndarray:
        if self.half:
            return rng.uniform(-self.half, self.half, n)
        return np.clip(rng.standard_normal(n), -3.0, 3.0) * self.std


# Chosen so that simulated flights scatter as much as the 26 real flights of 2021 did around
# their predictions: float altitude 0.7 km, climb rate 13 %, descent rate 10 %, sunset 9 min.
# Volume and absorptivity stand in for all the reasons one hand-built balloon differs from the next.
DEFAULT_SPREAD = {
    "volume_factor": Spread(0.10), "absorptivity": Spread(0.05), "convection_free": Spread(0.12),
    "drag_ascent": Spread(0.20), "drag_descent": Spread(0.10), "ground_albedo": Spread(0.08),
    "ground_temperature": Spread(6.0), "launch_time": Spread(half=300.0),
}


@dataclass
class Balloon:
    name: str
    launch: float            # epoch seconds UTC
    lat: float
    lon: float
    elevation: float
    overrides: dict[str, float] = field(default_factory=dict)


@dataclass
class Mission:
    balloons: list[Balloon]
    parameters: dict[str, float] = field(default_factory=dict)  # on top of the preset
    preset: str = "shab"
    forecast_file: str = ""
    hours: float = 18.0
    step_s: float = 5.0
    output_s: float = 60.0
    members: int = 200
    seed: int = 1
    spread: dict[str, Spread] = field(default_factory=lambda: dict(DEFAULT_SPREAD))

    def __post_init__(self):
        if not self.balloons:
            raise ParameterError("The mission has no balloons.")
        names = [b.name for b in self.balloons]
        if len(set(names)) != len(names):
            raise ParameterError("Every balloon needs its own name.")
        if not 0.1 <= self.step_s <= 20:
            raise ParameterError("step_s must be between 0.1 and 20 seconds.")
        if not (0 < self.hours <= 240 and self.output_s >= self.step_s):
            raise ParameterError("hours must be between 0 and 240, and output_s at least step_s.")
        if self.members < 0 or self.seed < 0:
            raise ParameterError("members and seed must be 0 or more.")
        for name in self.spread:
            params.check_name(name)
        for name in (*self.parameters, *(k for b in self.balloons for k in b.overrides)):
            if params.check_name(name) in params.LAUNCH_NAMES:  # it would lose to the balloon's own launch
                raise ParameterError(f"{name} is not a parameter to override. Change the balloon's launch, lat, lon or elevation.")

    def base(self, balloon: Balloon) -> np.ndarray:
        """The nominal parameter row of one balloon, which trusts the forecast wind."""
        row = self._row(balloon)
        row["wind_error"] = row["wind_error_low"] = 0.0
        return row

    def _row(self, balloon: Balloon) -> np.ndarray:
        return params.make({
            **preset(self.preset), **self.parameters, **balloon.overrides,
            "launch_time": balloon.launch, "launch_lat": balloon.lat,
            "launch_lon": balloon.lon, "launch_elevation": balloon.elevation,
        })

    def rows(self, members: int = 0) -> np.ndarray:
        """Parameter rows ``[balloon * (1 + members)]``. Row 0 of each balloon is the nominal flight."""
        if members < 0:
            raise ParameterError("members must be 0 or more.")
        rng = np.random.default_rng(self.seed)
        blocks = []
        for balloon in self.balloons:
            block = np.repeat(self._row(balloon), 1 + members)
            block[0] = self.base(balloon)[0]
            for name, spread in self.spread.items():
                spec = params.BY_NAME[name]
                block[name][1:] = np.clip(block[name][1:] + spread.draw(rng, members), spec.low, spec.high)
            blocks.append(block)
        return np.concatenate(blocks)

    def with_(self, **changes) -> "Mission":
        return replace(self, **changes)


def preset(name: str) -> dict[str, float]:
    """Named physics values: "shab" is the fitted defaults, "earthshab" the original equations."""
    if name == "shab":
        return {}
    if name not in PRESETS:
        raise ParameterError(f"Unknown preset '{name}'. Use one of: {', '.join(PRESETS)}.")
    text = resources.files("shab").joinpath("presets", f"{name}.toml").read_text(encoding="utf-8")
    return {k: float(v) for k, v in tomllib.loads(text).items()}


def load(path) -> Mission:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ParameterError(f"Mission file not found: {path}") from None
    except tomllib.TOMLDecodeError as exc:
        raise ParameterError(f"{path} is not valid TOML: {exc}") from None
    mission = from_dict(raw)
    if mission.forecast_file and not Path(mission.forecast_file).is_absolute():
        beside = path.parent / mission.forecast_file
        mission.forecast_file = str(beside if beside.exists() else mission.forecast_file)
    return mission


def from_dict(raw: dict) -> Mission:
    """Build a mission from the parsed TOML (the dashboard sends the same structure as JSON)."""
    _only(raw, {"preset", "forecast", "simulation", "parameters", "monte_carlo", "balloon"}, "mission")
    simulation = raw.get("simulation", {})
    _only(simulation, {"hours", "step_s", "output_s"}, "[simulation]")
    monte_carlo = dict(raw.get("monte_carlo", {}))
    _only(monte_carlo, {"members", "seed", "spread"}, "[monte_carlo]")
    spread = {**DEFAULT_SPREAD, **{k: _spread(k, v) for k, v in monte_carlo.pop("spread", {}).items()}}
    forecast = raw.get("forecast", {})
    _only(forecast, {"file"}, "[forecast]")
    if isinstance(raw.get("balloon"), dict):
        raise ParameterError("Write [[balloon]] in double brackets, one block per balloon.")
    return Mission(
        balloons=[_balloon(b, i) for i, b in enumerate(raw.get("balloon", []))],
        parameters={params.check_name(k): number(v, k) for k, v in raw.get("parameters", {}).items()},
        preset=raw.get("preset", "shab"),
        forecast_file=forecast.get("file", ""),
        spread=spread,
        **{k: number(v, k) for k, v in simulation.items()},
        **{k: number(v, k, int) for k, v in monte_carlo.items()},
    )


def _balloon(raw: dict, index: int) -> Balloon:
    label = raw.get("name", f"balloon {index + 1}")
    missing = {"launch", "lat", "lon", "elevation"} - raw.keys()
    if missing:
        raise ParameterError(f"{label} is missing {', '.join(sorted(missing))}.")
    try:
        launch = to_epoch(raw["launch"])
    except (TypeError, ValueError, AttributeError):  # AttributeError: a TOML date without a time
        raise ParameterError(f"{label}: launch time '{raw['launch']}' is not like 2026-06-21T14:00:00Z.") from None
    lat, lon, elevation = (number(raw[k], f"{label}: {k}") for k in ("lat", "lon", "elevation"))
    overrides = {params.check_name(k): number(v, f"{label}: {k}") for k, v in raw.items() if k not in _BALLOON_KEYS}
    return Balloon(str(label), launch, lat, lon, elevation, overrides)


def _spread(name: str, raw) -> Spread:
    params.check_name(name)
    if isinstance(raw, dict):
        _only(raw, {"std", "half"}, f"spread of {name}")
        if len(raw) != 1:
            raise ParameterError(f"Give the spread of {name} as either std or half.")
        return Spread(**{k: abs(number(v, f"spread of {name}")) for k, v in raw.items()})
    return Spread(std=abs(number(raw, f"spread of {name}")))


def _only(raw: dict, allowed: set[str], where: str):
    extra = set(raw) - allowed
    if extra:
        raise ParameterError(f"Unknown entry in {where}: {', '.join(sorted(extra))}. Allowed: {', '.join(sorted(allowed))}.")


def summary(mission: Mission) -> str:
    return "\n".join(f"{b.name}: {iso(b.launch)} from {b.lat:.4f}, {b.lon:.4f} at {b.elevation:.0f} m" for b in mission.balloons)


# ------------------------------------------------------------- planning helpers


def outlook(mission: Mission, days: int) -> Mission:
    """The same launches repeated on ``days`` consecutive days, to compare launch days."""
    return mission.with_(balloons=[
        replace(b, name=f"{b.name} {iso(b.launch + 86_400 * d)[:10]}", launch=b.launch + 86_400 * d)
        for d in range(days) for b in mission.balloons
    ])


def sweep(mission: Mission, name: str, values) -> Mission:
    """Every balloon once per value of one parameter, for example a range of payload masses."""
    params.check_name(name)
    return mission.with_(balloons=[
        replace(b, name=f"{b.name} {name}={v:g}", overrides={**b.overrides, name: float(v)})
        for b in mission.balloons for v in values
    ])
