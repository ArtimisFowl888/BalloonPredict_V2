"""The "earthshab" preset against stored output of the original program.

``data/earthshab_shab14v.csv`` is the original EarthSHAB run of flight SHAB14-V (1 s steps,
GFS winds of 22 August 2022), every ten minutes from launch to the start of the descent.
"""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from shab.config import Balloon, Mission
from shab.forecast import to_epoch
from shab.simulate import run


@pytest.fixture(scope="module")
def pair(example_forecast):
    old = pd.read_csv(Path(__file__).parent / "data" / "earthshab_shab14v.csv")
    balloon = Balloon("SHAB14-V", to_epoch(old.time[0]), 34.60, -106.80, 1000.0)
    mission = Mission([balloon], preset="earthshab", hours=15, step_s=5, output_s=600)
    new = run(mission, example_forecast, 0).nominal["SHAB14-V"]
    assert [to_epoch(t) for t in old.time] == new.time[:len(old)].tolist()
    return old, new


def test_heights_and_temperatures_match_the_original_until_sunset(pair):
    old, new = pair
    n = int((old.time <= "2022-08-23T01:35Z").sum())
    assert n == 70
    assert new["alt"][:n] == pytest.approx(old.altitude_m[:n], abs=25)
    # At one time of day in level flight the two agree to a few metres.
    assert new["alt"][20:60] == pytest.approx(old.altitude_m[20:60], abs=8)
    for column, field in (("T_internal_K", "T_internal"), ("T_air_K", "T_air")):
        assert new[field][:n] == pytest.approx(old[column][:n], abs=0.3)
    # The original steps the skin explicitly and starts it with a jolt, so skip the first point.
    assert new["T_surface"][1:n] == pytest.approx(old.T_surface_K[1:n], abs=0.35)


def test_sunset_comes_at_the_same_time(pair):
    """Through sunset a small timing difference is a large height difference, so compare times instead."""
    old, new = pair
    seconds = [to_epoch(t) for t in old.time]
    crossing = [np.interp(-19_000, -z[60:], t[60:]) for t, z in ((np.array(seconds), old.altitude_m.to_numpy()),
                                                                (new.time[:len(old)], new["alt"][:len(old)]))]
    assert crossing[1] == pytest.approx(crossing[0], abs=90)


def test_drift_matches_although_winds_are_read_differently(pair):
    """The original takes the nearest grid point once a minute; the new code interpolates every step."""
    old, new = pair
    n = len(old)
    assert new["lat"][:n] == pytest.approx(old.lat, abs=0.1)
    assert new["lon"][:n] == pytest.approx(old.lon, abs=0.2)
