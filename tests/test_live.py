"""Predicting the rest of a flight, and the tracker that does it every few minutes."""

import math
import time
from dataclasses import replace

import numpy as np
import pytest

from shab import engine, live, physics, simulate, tracker
from shab.aprs import AprsError, Fix, Recorded
from shab.compare import distance_km
from shab.config import load
from shab.flightdata import FlightDataError, SensorLog, Track, read_track
from shab.forecast import Forecast, ForecastError
from shab.live import CLIMBING, DOWN, FALLING, FLOATING, SINKING, WAITING, predict, tidy
from shab.params import ParameterError
from shab.tracker import Tracker, merged, replay

from conftest import EXAMPLE, MORNING

NOTHING = Track(*np.empty((4, 0)), SensorLog())


def cut(track, seconds):
    return track.between(-np.inf, track.time[0] + seconds)


@pytest.fixture(scope="module")
def real():
    """The example flight: its mission, forecast and measured track."""
    mission = load(EXAMPLE / "mission.toml").with_(members=60)
    return mission, simulate.load_forecast(mission.forecast_file), read_track(EXAMPLE / "track.csv")


# ------------------------------------------------------------------- starting in the air


def test_a_flight_continued_from_its_own_middle_ends_the_same(calm, plan, flight):
    """Stopping the model half way and starting it again there must change nothing."""
    rows = plan().base(plan().balloons[0])
    start = np.zeros(1, engine.START)
    i = 200
    for name, field in (("lat", "lat"), ("lon", "lon"), ("alt", "alt"), ("climb", "climb"), ("T_surface", "T_surface"), ("T_internal", "T_internal")):
        start[name] = flight[field][i]
    start["time"], start["wind_u"], start["wind_v"] = flight.time[i], np.nan, np.nan
    samples, landing, status = simulate.fly(rows, calm, 16, 5.0, starts=start)
    assert status[0] == engine.LANDED
    assert landing[0, 0] == pytest.approx(flight.landing["time"], abs=10)
    assert landing[0, 1:3] == pytest.approx([flight.landing["lat"], flight.landing["lon"]], abs=1e-3)


def test_a_measured_wind_error_turns_with_the_earth_and_fades():
    p = simulate.make()[0]
    quarter = 0.25 * 2 * math.pi / (2 * 7.292e-5 * math.sin(math.radians(35)))
    p["wind_memory_hours"] = 1e9
    assert physics.remembered_wind(p, 0.0, 0.0, 35.0, 3.0, 1.0) == pytest.approx((3, 1))
    assert physics.remembered_wind(p, quarter, 0.0, 35.0, 0.0, 2.0) == pytest.approx((2, 0), abs=1e-6)   # north becomes east: clockwise
    assert physics.remembered_wind(p, quarter, 0.0, -35.0, 0.0, 2.0) == pytest.approx((-2, 0), abs=1e-6)
    assert physics.remembered_wind(p, 0.0, -500.0, 35.0, 2.0, 0.0)[0] == pytest.approx(2 / math.e)


def test_members_agree_at_first_and_spread_later(calm, plan, flight, track_of):
    track = cut(track_of(flight), 5 * 3600)
    result = predict(plan({"members": 40}), "A", track, calm).result
    east = np.array([f["lon"][:20] for f in result.members["A"]])
    assert np.ptp(east[:, 0]) == 0 and east[:, 3].std() < 0.2 * east[:, 19].std()


# ------------------------------------------------------------------- what the track says


@pytest.mark.parametrize("hours, phase", [(1, CLIMBING), (5, FLOATING), (12.4, SINKING)])
def test_a_perfect_model_predicts_its_own_landing(calm, plan, flight, track_of, hours, phase):
    update = predict(plan(), "A", cut(track_of(flight), hours * 3600), calm)
    landing = update.result.nominal["A"].landing
    assert update.phase == phase and update.launch == pytest.approx(MORNING, abs=120)
    assert np.hypot(*update.wind_error) < 0.3 and update.mismatch < 600
    assert distance_km(landing["lat"], landing["lon"], flight.landing["lat"], flight.landing["lon"]) < 15
    assert abs(landing["time"] - flight.landing["time"]) < 900


def test_the_balloon_is_learned_from_its_climb_and_float(calm, plan, track_of):
    """The mission says 0.7 kg, but the balloon carried 1.6 kg. The track shows it."""
    heavy = simulate.run(plan(payload_mass=1.6), calm).nominal["A"]
    track = cut(track_of(heavy), 6 * 3600)
    update = predict(plan(), "A", track, calm)
    ahead = update.result.nominal["A"]
    assert ahead["alt"][60] == pytest.approx(np.interp(ahead.time[60], heavy.time, heavy["alt"]), abs=500)
    unaware = simulate.run(plan(), calm).nominal["A"]
    assert abs(unaware["alt"][420] - heavy["alt"][420]) > 700


def test_the_wind_is_corrected_where_the_balloon_is(plan, track_of):
    real_air = Forecast.uniform(u=9.0, v=-4.0, hours=36, start="2024-06-21T00:00Z")
    forecast = Forecast.uniform(u=5.0, hours=36, start="2024-06-21T00:00Z")
    flown = simulate.run(plan(), real_air).nominal["A"]
    update = predict(plan(), "A", cut(track_of(flown), 6 * 3600), forecast)
    assert update.wind_error == pytest.approx((4, -4), abs=0.3) and update.drift == pytest.approx((9, -4), abs=0.3)
    hour = update.result.nominal["A"]
    assert distance_km(hour["lat"][60], hour["lon"][60], np.interp(hour.time[60], flown.time, flown["lat"]),
                       np.interp(hour.time[60], flown.time, flown["lon"])) < 6  # 20 km without the correction


def test_waiting_moves_the_launch_to_now(calm, plan):
    late = MORNING + 3600
    ground = Track(late - 60.0 * np.arange(5)[::-1], np.full(5, 35.0), np.full(5, -106.0), 1500.0 + np.array([0, 20, -15, 9, 0]), SensorLog())
    for track, launch in ((NOTHING, MORNING), (ground, late)):
        update = predict(plan(), "A", track, calm)
        assert update.phase == WAITING and update.launch == launch
        assert update.result.nominal["A"].launch == launch


def test_one_report_from_a_balloon_already_up_is_enough(calm, plan, flight):
    i = 240
    first = Track(flight.time[i:i + 1], flight["lat"][i:i + 1], flight["lon"][i:i + 1], flight["alt"][i:i + 1], SensorLog())
    update = predict(plan({"members": 20}), "A", first, calm)
    assert update.phase == FLOATING and update.wind_error is None
    landing = update.result.nominal["A"].landing
    assert distance_km(landing["lat"], landing["lon"], flight.landing["lat"], flight.landing["lon"]) < 25


def test_a_torn_balloon_is_predicted_to_keep_falling(calm, plan, flight, track_of):
    up = cut(track_of(flight), 5 * 3600)
    t = np.arange(60.0, 420.0, 30.0)
    fall = 25 * t
    torn = Track(np.append(up.time, up.time[-1] + t), np.append(up.lat, np.full(len(t), up.lat[-1])),
                 np.append(up.lon, up.lon[-1] + 5 * t / 91_000), np.append(up.alt, up.alt[-1] - fall), SensorLog())
    update = predict(plan({"members": 20}), "A", torn, calm)
    landing = update.result.nominal["A"].landing
    assert update.phase == FALLING
    assert 5 * 60 < landing["time"] - torn.time[-1] < 40 * 60
    assert update.result.nominal["A"].top == pytest.approx(torn.alt[-1], abs=50)


def test_after_landing_there_is_nothing_left_to_predict(calm, plan, flight, track_of):
    track = track_of(flight)
    wait = 60.0 * np.arange(1, 30)
    lying = Track(np.append(track.time, track.time[-1] + wait), *(np.append(a, np.full(29, a[-1])) for a in (track.lat, track.lon, track.alt)), SensorLog())
    update = predict(plan(), "A", lying, calm)
    assert update.phase == DOWN and update.result is None and update.last["lat"] == track.lat[-1]


def test_only_the_newest_flight_in_a_log_counts(flight, track_of):
    track = track_of(flight)
    yesterday = replace(track, time=track.time - 86_400)
    both = Track(*(np.append(getattr(track, k), getattr(yesterday, k)) for k in ("time", "lat", "lon", "alt")), SensorLog())
    assert np.array_equal(tidy(both).time, track.time)
    both.alt[50] = 60_000.0
    assert len(tidy(both).time) == len(track.time) - 1


def test_a_forecast_that_does_not_reach_the_balloon_is_refused(calm, plan, flight, track_of):
    track = track_of(flight)
    with pytest.raises(ForecastError, match="outside the forecast area"):
        predict(plan(), "A", replace(track, lon=track.lon + 20 * np.linspace(0, 1, len(track.lon))), calm)
    with pytest.raises(ForecastError, match="Choose or download another forecast"):
        predict(plan(), "A", replace(track, time=track.time + 5 * 86_400), calm)
    with pytest.raises(ParameterError, match="No balloon called 'B'"):
        predict(plan(), "B", track, calm)


def test_tracking_improves_the_prediction_of_a_real_flight(real):
    mission, forecast, track = real
    end = track.lat[-1], track.lon[-1]
    before = simulate.run(mission, forecast, 0).nominal["SHAB14-V"].landing
    errors = [distance_km(before["lat"], before["lon"], *end)]
    for hours in (6, 10, 12.4):
        landing = predict(mission, "SHAB14-V", cut(track, hours * 3600), forecast, 0).result.nominal["SHAB14-V"].landing
        errors.append(distance_km(landing["lat"], landing["lon"], *end))
    assert errors[0] > 100 and errors[1] < 0.6 * errors[0] and errors[2] < 20 and errors[3] < 5, errors


# ------------------------------------------------------------------- the tracker


class Silent:
    """A source that hears nothing."""

    name, problem = "silent", ""

    def poll(self, wait):
        time.sleep(0.01)
        return []

    def close(self):
        self.closed = True


def test_a_replay_predicts_all_the_way_down(real):
    mission, forecast, track = real
    told = []
    t = replay(mission.with_(members=10), {"SHAB14-V": track}, forecast, speed=40_000, every=3600, onupdate=lambda b: told.append(b.update.phase))
    t.run()
    b = t.balloons["SHAB14-V"]
    assert not t.running and told[0] == WAITING and len(b.fixes) > 600 and b.error == ""
    assert b.history and b.history[-1]["at"] == track.time[-1]
    assert distance_km(b.history[-1]["lat"], b.history[-1]["lon"], track.lat[-1], track.lon[-1]) < 5
    assert b.plan.nominal["SHAB14-V"].launch == pytest.approx(b.update.launch, abs=60)


def test_the_tracker_waits_between_predictions_and_counts_each_report_once(calm, plan, flight, track_of):
    now = [flight.time[60]]
    t = Tracker(plan(), {"A": "KI5ABC-7"}, Silent(), calm, every=180, clock=lambda: now[0])
    t.remember("A", cut(track_of(flight), 3600))
    t.predict_due()
    b = t.balloons["A"]
    count, version = len(b.fixes), t.version
    t.hear(Fix("KI5ABC-7", flight.time[60], 1.0, 1.0, 1.0))  # the same time again
    t.hear(Fix("KI5ABC-9", flight.time[60] + 5, 1.0, 1.0, 1.0))  # somebody else
    t.hear(Fix("KI5ABC-7", flight.time[60] + 5, 1.0, 1.0, math.nan))
    assert len(b.fixes) == count and b.without_height == 1 and t.version == version + 1
    t.hear(Fix("KI5ABC-7", flight.time[61], flight["lat"][61], flight["lon"][61], flight["alt"][61]))
    now[0] += 60
    t.predict_due()
    assert len(b.history) == 1
    now[0] += 120
    t.predict_due()
    assert len(b.history) == 2
    assert list(merged(list(t.balloons.values())).nominal) == ["A"]


def test_a_new_tracker_keeps_what_was_heard(calm, plan, flight, track_of):
    old = Tracker(plan(), {"A": "KI5ABC-7"}, Silent(), calm, clock=lambda: flight.time[-1])
    old.remember("A", cut(track_of(flight), 7200))
    new = Tracker(plan(payload_mass=1.0), {"A": "KI5ABC-7"}, Silent(), calm)
    new.take_over(old)
    assert len(new.balloons["A"].fixes) == len(old.balloons["A"].fixes) > 100


def test_a_problem_with_one_prediction_does_not_end_the_tracking(calm, plan, flight, track_of):
    t = Tracker(plan(), {"A": "KI5ABC-7"}, Silent(), calm, every=0, clock=lambda: flight.time[-1] + 9e6)
    track = track_of(flight)
    t.remember("A", replace(track, time=track.time + 5 * 86_400))
    t.start()
    for _ in range(200):
        if t.balloons["A"].error:
            break
        time.sleep(0.05)
    assert "Choose or download another forecast" in t.balloons["A"].error and t.running
    t.stop()
    assert not t.running and t.source.closed


def test_wrong_requests_are_explained(calm, plan, flight, track_of):
    with pytest.raises(ParameterError, match="No balloon called 'B'"):
        Tracker(plan(), {"B": "KI5ABC-7"}, Silent(), calm)
    with pytest.raises(AprsError, match="at least one"):
        Tracker(plan(), {}, Silent(), calm)
    two = plan()
    two = two.with_(balloons=[two.balloons[0], replace(two.balloons[0], name="B")])
    with pytest.raises(AprsError, match="same callsign"):
        Tracker(two, {"A": "KI5ABC-7", "B": "ki5abc-7"}, Silent(), calm)
    t = Tracker(plan(), {"A": "KI5ABC-7"}, Silent(), calm, clock=lambda: MORNING)
    with pytest.raises(FlightDataError, match="ends in the future"):
        t.remember("A", track_of(flight))
