"""Comparing with and tuning to flights whose true answer is known, because the model made them."""

from dataclasses import replace

import numpy as np
import pytest

from shab import params
from shab.compare import Case, compare, distance_km, fit, implied_internal_temperature, replay
from shab.engine import FIELDS
from shab.flightdata import FlightDataError, SensorLog, Track
from shab.forecast import ForecastError
from shab.simulate import profile, run

TRUTH = {"absorptivity": 0.85, "drag_ascent": 2.0, "payload_mass": 1.0}


@pytest.fixture(scope="module")
def other(calm, plan):
    """A flight by a balloon that differs from the plan."""
    return run(plan(**TRUTH), calm).nominal["A"]


def test_distance():
    assert distance_km(0, 0, 0, 1) == pytest.approx(111.2, abs=0.1)
    assert distance_km(51.48, 0, 40.64, -73.78) == pytest.approx(5_555, rel=0.01)  # London to New York
    assert distance_km(10, 179.9, 10, -179.9) == pytest.approx(distance_km(10, 0, 10, 0.2))


def test_a_perfect_prediction_has_no_errors(calm, plan, flight, track_of):
    c = compare(plan({"step_s": 5.0}), track_of(flight, sensors=("T_internal", "T_surface", "T_air")), forecast=calm)
    m = c.metrics.set_index("quantity")
    for quantity in ("ascent rate (m/s)", "float altitude (m)", "descent rate (m/s)"):
        assert m.model[quantity] == pytest.approx(m.measured[quantity], rel=0.01)
    for quantity in ("descent start (min after measured)", "landing time (min after last fix)", "landing distance (km from last fix)"):
        assert m.model[quantity] == pytest.approx(0, abs=1)
    errors = c.temperatures.set_index(["sensor", "phase"])
    assert errors.rms_error_C.drop("ascent", level="phase").drop("all", level="phase").max() < 0.1
    assert set(errors.index.get_level_values("sensor")) == {"T_internal", "T_surface", "T_air"}
    assert np.nanmax(abs(c.table.model_altitude_m - c.table.altitude_m)) < 40  # it interpolates between samples


def test_errors_have_the_right_sign_and_phase(calm, plan, flight, track_of):
    """A sensor that reads 5 degrees low while floating: the model is 5 degrees higher, and only then."""
    track = track_of(flight)
    shape = profile(flight.time, flight["alt"])
    floating = (flight.time >= shape["float_start"]) & (flight.time <= shape["descent_start"])
    value = flight["T_internal"] - 5.0 * floating
    sensors = SensorLog({"T_internal": (flight.time, value)})
    errors = compare(plan({"step_s": 5.0}), track, sensors, forecast=calm).temperatures.set_index("phase")
    assert errors.mean_error_C["float"] == pytest.approx(5, abs=0.05)
    assert errors.mean_error_C["descent"] == pytest.approx(0, abs=0.1)
    assert errors.points["all"] == errors.points[["ascent", "float", "descent"]].sum()


def test_free_flight_and_replay_answer_different_questions(calm, plan, other, track_of):
    """On its measured track, the temperature error is that of the heat model alone."""
    c = compare(plan(**{**TRUTH, "drag_ascent": 4.0}), track_of(other, sensors=("T_internal",)), forecast=calm)
    assert abs(c.table.model_altitude_m - c.table.altitude_m).max() > 300
    assert c.temperatures.set_index("phase").rms_error_C["float"] < 0.1


@pytest.mark.parametrize("extra", [{}, {"helium_lift": 1.0}])
def test_temperature_implied_by_the_climb(calm, plan, track_of, extra):
    f = run(plan(**extra), calm).nominal["A"]
    row, track = f.parameters, track_of(f)
    state = replay(np.atleast_1d(row), calm, track)[0]
    implied = implied_internal_temperature(row, track, state)
    steady = slice(40, 500)
    assert implied[steady] == pytest.approx(f["T_internal"][steady], abs=2.0)
    assert np.median(implied[steady] - f["T_internal"][steady]) == pytest.approx(0, abs=0.3)


def test_choice_of_balloon(calm, plan, flight, track_of):
    with pytest.raises(params.ParameterError, match="No balloon called 'B'"):
        compare(plan(), track_of(flight), balloon="B", forecast=calm)


def test_a_track_from_elsewhere_is_refused(calm, plan, flight, track_of):
    """The edges of a forecast repeat for ever, so this used to give plausible nonsense."""
    t = track_of(flight)
    for days in (-30, -1, 1, 30):
        moved = Track(t.time + 86_400 * days, t.lat, t.lon, t.alt, t.sensors)
        for use in (lambda x: compare(plan(), x, forecast=calm),
                    lambda x: fit([Case(plan(), plan().balloons[0], x, SensorLog(), calm)], ["drag_ascent"])):
            with pytest.raises(FlightDataError, match="not at the same time"):
                use(moved)
    with pytest.raises(ForecastError, match="outside the forecast area"):
        compare(plan(), Track(t.time, t.lat + 30, t.lon, t.alt, t.sensors), forecast=calm)
    with pytest.raises(FlightDataError, match="no flight"):
        compare(plan(), Track(t.time, t.lat, t.lon, t.alt * 0, t.sensors), forecast=calm)


# ------------------------------------------------------------------------- tuning


def test_fit_recovers_known_parameters(calm, plan, other, track_of):
    track = track_of(other, every=3, sensors=("T_internal", "T_surface"), noise=1.0)
    mission = plan(payload_mass=TRUTH["payload_mass"])
    result = fit([Case(mission, mission.balloons[0], track, SensorLog(), calm)], ["absorptivity", "drag_ascent"])
    table = result.table().set_index("parameter")
    assert table.before.to_dict() == {n: params.BY_NAME[n].default for n in ("absorptivity", "drag_ascent")}
    assert table.after["absorptivity"] == pytest.approx(0.85, abs=0.02)
    assert table.after["drag_ascent"] == pytest.approx(2.0, abs=0.15)
    assert (abs(table.after - [0.85, 2.0]) < 3 * table.uncertainty).all() and (table.uncertainty > 0).all()
    assert result.rms_after < 0.5 < result.rms_before
    assert "absorptivity = 0.8" in result.toml() and result.toml().startswith("[parameters]\n")


def test_fit_to_two_flights_together(calm, plan, track_of):
    cases = []
    for mass in (0.4, 1.4):
        flown = run(plan(payload_mass=mass, volume_factor=0.85), calm).nominal["A"]
        mission = plan(payload_mass=mass)
        cases.append(Case(mission, mission.balloons[0], track_of(flown, every=5), SensorLog(), calm))
    result = fit(cases, ["volume_factor"])
    assert result.after[0] == pytest.approx(0.85, abs=0.01)


@pytest.mark.parametrize("name, value, tolerance", [
    ("cloud_fraction", 0.4, 0.04), ("air_temperature_offset", -6.0, 0.3), ("helium_lift", 1.0, 0.05)])
def test_fit_can_move_a_parameter_that_starts_at_zero(calm, plan, track_of, name, value, tolerance):
    """Zero has no "30 percent of itself", and is the lower limit of most of these."""
    flown = run(plan(**{name: value}), calm).nominal["A"]
    result = fit([Case(plan(), plan().balloons[0], track_of(flown, every=5), SensorLog(), calm)], [name])
    assert result.before[0] == 0 and result.after[0] == pytest.approx(value, abs=tolerance)


def test_fit_leaves_a_parameter_the_data_say_nothing_about(calm, plan, flight, track_of):
    """Descent drag cannot show in a track that stops at float; the starting value and a wide uncertainty come back."""
    up = track_of(flight).between(0, flight.time[400])
    result = fit([Case(plan(), plan().balloons[0], up, SensorLog(), calm)], ["drag_descent"])
    assert result.after[0] == pytest.approx(result.before[0], rel=0.02)
    assert result.uncertainty[0] > 0.2 * result.before[0]


@pytest.mark.parametrize("names, words", [([], "at least one"), (["launch_time"], "launch itself"), (["drag"], "Unknown")])
def test_fit_refuses(calm, plan, flight, track_of, names, words):
    with pytest.raises(params.ParameterError, match=words):
        fit([Case(plan(), plan().balloons[0], track_of(flight), SensorLog(), calm)], names)


def test_one_bad_fix_does_not_chill_the_replay(calm, plan, flight, track_of):
    """A 250 m jump between fixes 15 s apart is not a climb of 17 m/s."""
    track = track_of(flight)
    middle = len(track.time) // 2
    glitch = Track(*(np.insert(a, middle + 1, a[middle] + d) for a, d in (
        (track.time, 15.0), (track.lat, 0.0), (track.lon, 0.0), (track.alt, -250.0))), SensorLog())
    row = plan().base(plan().balloons[0])
    steady = replay(row, calm, track)[0][:, FIELDS.index("T_surface")]
    jumped = replay(row, calm, glitch)[0][:, FIELDS.index("T_surface")]
    assert abs(np.delete(jumped, middle + 1) - steady).max() < 6


def test_a_forecast_that_ends_before_the_flight_is_refused(calm, plan, flight, track_of):
    track = track_of(flight)
    short = calm.crop((30, 40), (-111, -101), (track.time[0] - 3600, track.time[0] + 7200))
    with pytest.raises(ForecastError, match="forecast ends"):
        compare(plan(), track, forecast=short)
    narrow = replace(calm, data=calm.data.copy())
    track.lon[-1] += 40
    with pytest.raises(ForecastError, match="out of the forecast area"):
        compare(plan(), track, forecast=narrow)
