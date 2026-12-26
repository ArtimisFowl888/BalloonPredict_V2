"""Summaries of flights, landing areas, and running whole missions."""

import json
import time
from dataclasses import replace

import numpy as np
import pytest

from shab import simulate
from shab.config import DEFAULT_SPREAD, Spread
from shab.forecast import Forecast, ForecastError, to_epoch
from shab.simulate import landing_ellipse, load_forecast, profile, run

from conftest import MORNING


def shape(minutes, heights, step=60.0):
    t = np.arange(0, minutes[-1] * 60 + 1, step)
    return 1000.0 + t, np.interp(t, 60 * np.array(minutes), heights)


def test_profile_of_a_hand_drawn_flight():
    """Two hours up at 2.5 m/s after half an hour on the ground, float, down at 5 m/s."""
    t, z = shape([0, 30, 150, 500, 560], [1000, 1000, 19_000, 19_000, 1000])
    p = profile(t, z)
    assert (p["max_alt"], p["float_alt"]) == (19_000, 19_000)
    assert p["ascent_rate"] == pytest.approx(2.5, rel=0.02)
    assert p["descent_rate"] == pytest.approx(5.0, rel=0.02)
    assert p["float_start"] - 1000 == pytest.approx(150 * 60 - 0.05 * 120 * 60, abs=61)
    assert p["descent_start"] - 1000 == pytest.approx(506 * 60, abs=61)


def test_profile_does_not_depend_on_sampling():
    a, b = (profile(*shape([0, 90, 500, 600], [500, 17_000, 18_000, 500], step)) for step in (10.0, 300.0))
    for key in ("float_alt", "ascent_rate", "descent_rate"):
        assert a[key] == pytest.approx(b[key], rel=0.05)


def test_profile_of_a_track_that_stops_in_the_air_or_never_rises():
    p = profile(*shape([0, 90, 300], [500, 17_000, 17_500]))
    assert p["ascent_rate"] > 0 and p["descent_rate"] is None and p["descent_start"] is None
    assert set(profile(*shape([0, 90], [500, 600])).values()) == {None}


def test_table_and_summary_use_everyday_units(flight):
    table, s = flight.table(), flight.summary()
    assert table.time[0].isoformat() == "2024-06-21T14:00:00+00:00"
    assert (table.time.diff().dropna().dt.total_seconds() == 60).all()
    assert table.T_air_C.min() == pytest.approx(-56.5, abs=0.1) and table.pressure_hPa.max() == pytest.approx(845.6, abs=0.5)
    assert s["float_T_air_C"] == pytest.approx(-56.5, abs=0.1) and 20 < s["float_T_internal_C"] < 50
    assert json.loads(json.dumps(s)) == s  # plain numbers and text only


# ------------------------------------------------------------------ landing areas


def test_landing_ellipse_holds_its_share():
    Outline = pytest.importorskip("matplotlib.path").Path
    rng = np.random.default_rng(0)
    km = rng.multivariate_normal([0, 0], [[900, 500], [500, 400]], 20_000)
    lat, lon = 60 + km[:, 1] / 111.2, 10 + km[:, 0] / 111.2 / np.cos(np.radians(60))
    for share in (0.5, 0.9):
        outline = landing_ellipse(lat, lon, share)
        assert outline[0] == outline[-1]
        assert Outline(outline).contains_points(np.column_stack([lat, lon])).mean() == pytest.approx(share, abs=0.015)


@pytest.fixture(scope="module")
def many(calm, plan):
    return run(plan({"members": 60, "step_s": 20.0, "seed": 2}), calm)


def test_landing_area(many):
    area = many.landing_area("A")
    assert area["members"] == 60 and sum(area["status"].values()) == 60
    assert area["landed"] == len(area["points"]) == area["status"]["landed"] > 40
    assert area["center"][0] == pytest.approx(35, abs=0.5) and -104 < area["center"][1] < -102
    assert area["time"]["p10"] < area["time"]["p50"] < area["time"]["p90"]
    assert area["float_alt"]["p10"] < area["float_alt"]["p50"] < area["float_alt"]["p90"]
    inner, outer = (np.ptp(np.array(area["ellipses"][k]), axis=0) for k in ("50", "90"))
    assert (outer / inner) == pytest.approx(np.sqrt(np.log(0.1) / np.log(0.5)), rel=0.01)


def test_landing_area_of_an_unknown_or_stuck_balloon(calm, plan):
    assert run(plan(), calm).landing_area("A") == {
        "members": 0, "landed": 0, "status": {}, "points": [], "ellipses": {}}
    stuck = run(plan({"members": 5}, payload_mass=50), calm).landing_area("A")
    assert stuck["landed"] == 0 and stuck["status"] == {"never became buoyant": 5}


def test_the_date_line_does_not_split_a_landing_area(plan):
    """The same flight in the same wind must give the same area, wherever it is on the globe."""
    areas = []
    for lon, launch in ((60.0, "2024-06-21T02:30Z"), (177.3, "2024-06-20T18:40:48Z")):  # equal sun time
        forecast = Forecast.uniform(u=5.0, hours=48, lon=lon, start="2024-06-20T00:00Z")
        mission = plan({"members": 40, "step_s": 20.0}, lon=lon, launch=to_epoch(launch))
        result = run(mission, forecast)
        area = result.landing_area("A")
        outline = np.array(area["ellipses"]["90"])
        areas.append(((area["center"][1] - lon) % 360, *np.ptp(outline, axis=0), np.ptp(np.array(area["points"])[:, 1])))
        assert -180 <= result.nominal["A"]["lon"].min() <= result.nominal["A"]["lon"].max() < 180
    assert areas[0][0] == pytest.approx(2.8, abs=0.5)
    assert areas[1] == pytest.approx(areas[0], rel=0.05)


def test_members_that_end_before_their_first_sample(calm, plan):
    """A member can draw a launch place or time outside the forecast. That is a result, not a crash."""
    spread = {**DEFAULT_SPREAD, "launch_lat": Spread(0.5)}
    result = run(plan({"members": 30, "spread": spread, "step_s": 20.0}, lat=25.1), calm)
    empty = [f for f in result.members["A"] if len(f.samples) == 0]
    assert empty and all(f.top == 1500 and f.summary()["float_alt"] is None for f in empty)
    area = result.landing_area("A")
    assert area["status"]["drifted out of the forecast area"] >= len(empty) and area["landed"] > 0


# ------------------------------------------------------------------ whole missions


def test_run_refuses_launches_outside_the_forecast(calm, plan):
    for wrong in (plan(lat=60.0), plan(launch=MORNING + 30 * 86_400)):
        with pytest.raises(ForecastError, match="^A: .*outside the forecast"):
            run(wrong, calm)
    with pytest.raises(ValueError, match="members"):
        run(plan(), calm, -1)


def test_longitude_can_be_written_either_way(calm, plan):
    west, east = (run(plan({"step_s": 20.0}, lon=lon), calm).nominal["A"] for lon in (-106.0, 254.0))
    np.testing.assert_allclose(west.samples, east.samples, atol=1e-6)


def test_output_interval_only_changes_the_sampling(calm, plan):
    often, seldom = (run(plan({"output_s": s, "hours": 5}), calm).nominal["A"] for s in (60.0, 600.0))
    np.testing.assert_array_equal(often.samples[::10], seldom.samples)
    np.testing.assert_array_equal(often.time[::10], seldom.time)
    odd = run(plan({"output_s": 64.0, "step_s": 10.0, "hours": 5}), calm).nominal["A"]  # not a whole number of steps
    assert np.interp(odd.time, often.time, often["alt"]) == pytest.approx(odd["alt"], abs=5)


def test_two_balloons_do_not_affect_each_other(calm, plan):
    one = plan({"step_s": 20.0})
    both = one.with_(balloons=[replace(one.balloons[0], name="heavy", overrides={"payload_mass": 1.5}), *one.balloons])
    result = run(both, calm, 3)
    np.testing.assert_array_equal(result.nominal["A"].samples, run(one, calm).nominal["A"].samples)
    assert result.nominal["heavy"]["alt"].max() < result.nominal["A"]["alt"].max() - 300
    assert [len(v) for v in result.members.values()] == [3, 3]
    for name in ("heavy", "A"):
        assert {f.name for f in result.members[name]} == {name}
        assert {float(f.parameters["payload_mass"]) for f in result.members[name]} == {float(result.nominal[name].parameters["payload_mass"])}


def test_forecast_file_is_reused_until_it_changes(tmp_path, calm):
    small = calm.crop((34, 36), (-107, -105), calm.times[:2])
    path = small.save(tmp_path / "f.nc")
    first = load_forecast(path)
    assert load_forecast(str(path)) is first
    small.data[..., 1] = 9.0
    time.sleep(0.02)
    small.save(path)
    assert load_forecast(path).data[..., 1].max() == pytest.approx(9, abs=0.01)
    with pytest.raises(ForecastError, match="shab download"):
        load_forecast(tmp_path / "none.nc")


def test_two_hundred_flights_are_quick(calm, plan):
    """They take about a second on two old cores. The limit only catches something going badly wrong."""
    mission = plan({"members": 200, "step_s": 5.0})
    run(mission, calm, 1)  # compile
    begin = time.perf_counter()
    result = run(mission, calm)
    assert time.perf_counter() - begin < 20
    assert result.landing_area("A")["landed"] > 150


def test_warm_up_runs():
    simulate.warm_up()
