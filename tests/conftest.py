"""Shared fixtures: a calm standard atmosphere, a balloon to fly in it, and the real example flight."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from shab import config, simulate
from shab.config import Balloon, Mission
from shab.flightdata import SensorLog, Track
from shab.forecast import Forecast, to_epoch

EXAMPLE = Path(__file__).parents[1] / "examples" / "shab14v"
MORNING = to_epoch("2024-06-21T14:00Z")  # two hours after sunrise at the launch site


@pytest.fixture(scope="session")
def example() -> Path:
    """Folder of the example flight."""
    return EXAMPLE


@pytest.fixture(scope="session")
def example_forecast() -> Forecast:
    return Forecast.load(EXAMPLE / "forecast.nc")


@pytest.fixture(scope="session")
def calm() -> Forecast:
    """36 hours of standard atmosphere with a 5 m/s wind from the west."""
    return Forecast.uniform(u=5.0, hours=36, start="2024-06-21T00:00Z")


@pytest.fixture(scope="session")
def plan():
    """``plan(diameter=5, ...)`` is a mission with one balloon; mission settings go in ``settings``."""

    def build(settings=None, launch=MORNING, lat=35.0, lon=-106.0, elevation=1500.0, name="A", **parameters) -> Mission:
        balloon = Balloon(name, launch, lat, lon, elevation)
        return Mission([balloon], parameters, **{"hours": 16, "members": 0, "step_s": 10.0, **(settings or {})})

    return build


@pytest.fixture(scope="session")
def flight(calm, plan):
    """A whole ordinary flight in calm air: ascent, float, sunset, landing."""
    return simulate.run(plan({"step_s": 5.0}), calm).nominal["A"]


@pytest.fixture(scope="session")
def track_of():
    """Turn a simulated flight into the measured track a perfect GPS would have logged.

    The track is a copy, so a test may change it without changing ``flight`` for all tests after it.
    """

    def build(flight, every=1, sensors=(), noise=0.0) -> Track:
        rng = np.random.default_rng(0)
        t, lat, lon, alt = (np.array(a[::every]) for a in (flight.time, flight["lat"], flight["lon"], flight["alt"]))
        readings = {s: (t.copy(), flight[s][::every] + noise * rng.normal(size=len(alt))) for s in sensors}
        return Track(t, lat, lon, alt + 10 * noise * rng.normal(size=len(alt)), SensorLog(readings))

    return build


@pytest.fixture
def mission_file(tmp_path, calm):
    """A complete mission file next to a small forecast file, for the command line."""
    calm.crop((34, 36), (-107, -101), (calm.times[4], calm.times[-1])).save(tmp_path / "calm.nc")
    path = tmp_path / "mission.toml"
    path.write_text(f"""
[forecast]
file = "calm.nc"
[simulation]
hours = 16
step_s = 10
[parameters]
diameter = 6.0
[monte_carlo]
members = 12
[[balloon]]
name = "A"
launch = "{config.iso(MORNING)}"
lat = 35.0
lon = -106.0
elevation = 1500
""", encoding="utf-8")
    return path
