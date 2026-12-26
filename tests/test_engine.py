"""The compiled flight loop: interpolation, integration, how flights end, random wind errors, replay."""

import numba
import numpy as np
import pytest

from shab import engine, params, simulate
from shab.compare import replay
from shab.config import Balloon, Mission, Spread
from shab.engine import FLYING, FORECAST_ENDED, LANDED, LEFT_AREA, NEVER_LAUNCHED
from shab.forecast import Forecast, to_epoch
from shab.simulate import run

from conftest import MORNING


def fly_one(forecast, mission):
    return run(mission, forecast, 0).nominal[mission.balloons[0].name]


# --------------------------------------------------------------- interpolation


@pytest.fixture(scope="module")
def sloping():
    """A forecast that is linear in every direction, so interpolation must reproduce it exactly."""
    times, lats, lons = 1.7e9 + np.array([0, 3600, 3 * 3600.0]), np.arange(30.0, 34), np.arange(-100.0, -95)
    levels = np.array([1000.0, 700, 400, 100])
    t, y, x, k = np.meshgrid(times - 1.7e9, lats, lons, np.arange(4), indexing="ij")
    z = 5000.0 * k + 10 * (y - 30) + 3 * (x + 100) + t / 3600
    data = np.stack([z, z / 1000 + y, 20 - z / 500 - x / 10, 290 - 0.006 * z], axis=-1).astype(np.float32)
    orog = (100 * (y - 30) + 20 * (x + 100))[0, :, :, 0]
    return Forecast(times, levels, lats, lons, data, orog)


@pytest.mark.parametrize("hour, lat, lon, z", [
    (0.0, 30.0, -100.0, 0.0), (0.5, 31.25, -98.4, 2_500.0), (2.0, 32.9, -96.7, 7_777.0), (3.0, 33.0, -96.0, 14_000.0),
])
def test_interpolation_is_exact_for_linear_fields(sloping, hour, lat, lon, z):
    u, v, t, p, *_ = engine.weather(sloping.grid, 1.7e9 + hour * 3600, lat, lon, z, 0, 0)
    assert (u, v, t) == pytest.approx((z / 1000 + lat, 20 - z / 500 - lon / 10, 290 - 0.006 * z), abs=2e-3)
    # Pressure is exponential in height between the levels.
    level = (z - 10 * (lat - 30) - 3 * (lon + 100) - hour) / 5000
    assert np.log(p / 100) == pytest.approx(np.interp(level, range(4), np.log(sloping.levels_hpa)), abs=1e-3) or level < 0


def test_interpolation_does_not_depend_on_the_first_guess(sloping):
    answers = {engine.weather(sloping.grid, 1.7e9 + 5000, 31.5, -97.5, 9_000.0, it, k) for it in (0, 1) for k in (0, 1, 2, 9)}
    assert len(answers) == 1


def test_beyond_top_and_bottom_wind_holds_and_pressure_continues(sloping):
    g = sloping.grid
    edge, above = (engine.weather(g, 1.7e9, 30.0, -100.0, z, 0, 0) for z in (15_000.0, 20_000.0))
    assert above[:3] == pytest.approx(edge[:3])
    assert above[3] == pytest.approx(edge[3] / 4)  # 400 to 100 hPa in the last 5 km, so a quarter again
    assert engine.weather(g, 1.7e9, 30.0, -100.0, -500.0, 0, 0)[3] > 1000e2


def test_terrain_is_bilinear(sloping):
    assert engine.terrain(sloping.grid, 31.5, -97.25) == pytest.approx(150 + 55)
    assert engine.terrain(sloping.grid, 33.0, -96.0) == pytest.approx(300 + 80, abs=0.01)


# ----------------------------------------------------------------- a whole flight


def test_an_ordinary_flight(flight):
    s = flight.summary()
    assert flight.status == LANDED
    assert 1.5 < s["ascent_rate"] < 2.6 and 18_000 < s["float_alt"] < 21_000 and 1.5 < s["descent_rate"] < 3
    # Local sunset is at 02:20 UTC; the balloon starts down before that and lands in the dark.
    assert "2024-06-22T01:00" < s["descent_start"] < "2024-06-22T02:40" < s["landing"]["time"]


def test_climb_is_the_terminal_speed_of_the_lift(flight):
    climbing = slice(30, 120)
    lift, rho = flight["net_lift"][climbing], (flight["pressure"] / 287.058 / flight["T_air"])[climbing]
    assert flight["climb"][climbing] == pytest.approx(np.sqrt(2 * lift / (rho * flight.parameters["drag_ascent"] * np.pi * 9)), rel=2e-3)


def test_heat_adds_up_to_zero_at_float(flight):
    f = flight
    left_over = f["q_sun"] + f["q_ir_in"] - f["q_ir_out"] - f["q_air"] - f["q_internal"]
    assert abs(left_over[250:600]).max() < 1e-3 * f["q_sun"].max()
    assert abs(f["q_internal"][250:600]).max() < 1e-3 * f["q_sun"].max()


def test_film_and_internal_air_store_exactly_the_heat_they_receive(calm, plan):
    f = fly_one(calm, plan({"hours": 2, "step_s": 1.0, "output_s": 1.0}, mouth_inflow=0))
    net = f["q_sun"] + f["q_ir_in"] - f["q_ir_out"] - f["q_air"] - f["q_internal"]
    stored = f.parameters["envelope_mass"] * f.parameters["envelope_cp"] * (f["T_surface"][-1] - f["T_surface"][0])
    assert net[:-1].sum() == pytest.approx(stored, rel=0.01)
    # Internal air: heat in = enthalpy gained + work done expanding (cp dT - dp / rho per kilogram).
    t, p = f["T_internal"], f["pressure"]
    mass = p * f.parameters["volume_factor"] * np.pi / 6 * 216 / (287.058 * t)
    gained = mass[:-1] * (1003.8 * np.diff(t) - 287.058 * t[:-1] * np.diff(np.log(p)))
    assert gained.sum() == pytest.approx(f["q_internal"][:-1].sum(), rel=0.01)


def test_skin_is_hottest_in_the_sun_and_coolest_in_the_shade(flight):
    settled = np.arange(len(flight.time)) > 10  # the first minutes are all warming up
    day = settled & (flight["q_sun"] > 2000)
    assert (flight["T_skin_hot"] > flight["T_surface"])[day].all()
    assert (flight["T_surface"] > flight["T_skin_cool"])[day].all()
    night = flight["q_sun"] == 0
    assert night.sum() > 30
    assert flight["T_skin_hot"][night] == pytest.approx(flight["T_skin_cool"][night])


def test_no_sunlight_after_dark(flight):
    late = flight.time > to_epoch("2024-06-22T03:00Z")
    assert late.sum() > 30 and (flight["q_sun"][late] == 0).all()
    assert flight["q_sun"][flight.time < to_epoch("2024-06-22T01:00Z")].min() > 0


def test_poor_darkening_means_a_cooler_slower_lower_balloon(calm, plan):
    """Absorptivity 0.75 instead of 0.97. The model reacts less than the 1 m/s and 2 km quoted for real balloons."""
    dark, pale = (fly_one(calm, plan(absorptivity=a)).summary() for a in (0.97, 0.75))
    assert -25 < pale["float_T_internal_C"] - dark["float_T_internal_C"] < -8
    assert -1.2 < pale["ascent_rate"] - dark["ascent_rate"] < -0.15
    assert -2_500 < pale["float_alt"] - dark["float_alt"] < -500


# ---------------------------------------------------------------------- numerics


def test_step_size_does_not_matter(calm, plan):
    fine, coarse = (fly_one(calm, plan({"step_s": s})) for s in (1.0, 10.0))
    n = min(len(fine.time), len(coarse.time))
    assert abs(len(fine.time) - len(coarse.time)) <= 1
    assert abs(fine["alt"][:n] - coarse["alt"][:n]).max() < 20
    assert abs(fine["T_internal"][:n] - coarse["T_internal"][:n]).max() < 0.8
    assert fine.landing["time"] == pytest.approx(coarse.landing["time"], abs=30)
    assert fine.landing["lon"] == pytest.approx(coarse.landing["lon"], abs=0.002)


def _limits():
    specs = [s for s in params.SPECS if s.group != "launch"]
    return [(s.name, v) for s in specs for v in (s.low, s.high)]


@pytest.mark.parametrize("step", [5.0, 20.0])
def test_every_parameter_can_go_to_its_limits(calm, plan, step):
    cases = _limits()
    mission = plan()
    rows = np.concatenate([params.make({**dict(zip(params.LAUNCH_NAMES, (MORNING, 35, -106, 1500))), name: value})
                           for name, value in cases])
    samples, landing, status = simulate.fly(rows, calm, mission.hours, step, 600.0)
    for i, case in enumerate(cases):
        seen = samples[i][np.isfinite(samples[i][:, 2])]
        assert len(seen) > 20 and np.isfinite(seen).all(), case
        assert 180 < seen[:, 6:9].min() and seen[:, 6:9].max() < 750, case  # kelvin
        assert (seen[:, 2] > 1499).all() and abs(seen[:, 3]).max() < 60, case
        assert status[i] in (FLYING, LANDED, NEVER_LAUNCHED), case


@pytest.mark.parametrize("legacy", [0, 1])
def test_random_extreme_combinations_stay_finite(calm, legacy):
    rng, n = np.random.default_rng(5), 400
    rows = params.make(dict(zip(params.LAUNCH_NAMES, (MORNING, 35, -106, 1500))), n)
    for s in params.SPECS:
        if s.group != "launch":
            ends = rng.choice([s.low, s.high], n)
            rows[s.name] = np.where(rng.random(n) < 0.4, ends, rng.uniform(s.low, s.high, n))
    rows["legacy_physics"] = legacy
    samples, _, status = simulate.fly(rows, calm, 16, 20.0, 600.0)
    seen = samples[np.isfinite(samples[..., 2])]
    assert np.isfinite(seen).all() and seen[:, 6:9].max() < 1500
    if not legacy:  # EarthSHAB lets the ground reflect negative sunlight at night
        assert seen[:, 6:9].min() > 50
    assert {LANDED, NEVER_LAUNCHED} <= set(status)


# --------------------------------------------------------------- how flights end


def test_landing_is_on_the_ground_at_the_launch_site_height(flight):
    down = flight.landing
    assert down["alt"] == 1500 and down["speed"] < 0
    assert flight["alt"][-1] > 1500 and 0 < down["time"] - flight.time[-1] <= 60
    left = (flight["alt"][-1] - 1500) / -flight["climb"][-1]
    assert down["time"] - flight.time[-1] == pytest.approx(left, abs=10)


@pytest.mark.parametrize("wind, ground", [(8.0, 800.0), (0.0, 1500.0)])
def test_landing_on_terrain_that_differs_from_the_launch_site(plan, wind, ground):
    """Terrain says 800 m everywhere while the pad is stated at 1500 m: trust the pad there, the terrain far away."""
    forecast = Forecast.uniform(u=wind, hours=36, start="2024-06-21T00:00Z", orog=800.0)
    f = fly_one(forecast, plan())
    assert f["alt"][0] == 1500
    assert f.landing["alt"] == pytest.approx(ground, abs=1)
    assert f["alt"][-1] > ground


def test_too_heavy_never_launches(calm, plan):
    f = fly_one(calm, plan(payload_mass=20))
    assert f.status == NEVER_LAUNCHED and f.landing is None
    assert (f["alt"] == 1500).all() and (f["lat"] == 35).all() and (f["wind_u"] == 0).all()
    assert f["net_lift"].max() < 0
    assert f.summary()["status"] == "never became buoyant" and f.summary()["float_alt"] is None


def test_waits_on_the_ground_until_the_sun_is_up(calm, plan):
    f = fly_one(calm, plan(launch=to_epoch("2024-06-21T09:00Z")))
    up = f.time[np.argmax(f["alt"] > 1550)]
    assert to_epoch("2024-06-21T11:55Z") < up < to_epoch("2024-06-21T14:00Z")  # sunrise is at 11:50
    assert (f["lon"][f.time < up - 900] == -106).all()


def test_leaving_the_area_is_reported(plan):
    f = fly_one(Forecast.uniform(u=40.0, hours=36, start="2024-06-21T00:00Z", half_width=3), plan())
    assert f.status == LEFT_AREA and f.landing is None
    assert f["lon"][-1] == pytest.approx(-103, abs=0.1)


def test_forecast_running_out_is_reported(plan):
    f = fly_one(Forecast.uniform(hours=18, start="2024-06-21T00:00Z"), plan())
    assert f.status == FORECAST_ENDED and f.landing is None
    assert f.time[-1] == to_epoch("2024-06-21T18:00Z")


def test_running_out_of_simulated_time_is_reported(calm, plan):
    f = fly_one(calm, plan({"hours": 3}))
    assert f.status == FLYING and len(f.time) == 3 * 60 + 1


def test_drift_follows_the_wind():
    """10 m/s to the north-east for the time in the air, at 60 degrees north where meridians are close."""
    forecast = Forecast.uniform(u=6.0, v=8.0, hours=36, lat=60.0, lon=10.0, start="2024-06-21T00:00Z")
    f = fly_one(forecast, Mission([Balloon("N", to_epoch("2024-06-21T06:00Z"), 60.0, 10.0, 0.0)], hours=6, members=0))
    up = np.argmax(f["alt"] > 0)
    seconds = f.time[-1] - f.time[up]
    r = 6_371_229 + f["alt"][up:].mean()
    assert f["lat"][-1] - 60 == pytest.approx(np.degrees(8 * seconds / r), rel=0.01)
    mean_lat = np.radians(f["lat"][up:].mean())
    assert f["lon"][-1] - 10 == pytest.approx(np.degrees(6 * seconds / r / np.cos(mean_lat)), rel=0.01)


# --------------------------------------------------------------- launch methods


def test_tow_balloon(calm, plan):
    f = fly_one(calm, plan(tow_altitude=12_000, tow_speed=6))
    towed = (f["alt"] > 1500) & (f["alt"] < 11_900) & (f.time < f.time[0] + 1800)
    assert towed.sum() > 20 and (f["climb"][towed] == 6).all()
    assert f["T_internal"][towed] == pytest.approx(f["T_air"][towed], abs=0.6)  # it hangs empty
    assert abs(np.diff(f["T_surface"][towed])).max() > 0.5                       # but its skin is out in the weather
    free = fly_one(calm, plan())
    assert f.summary()["float_alt"] == pytest.approx(free.summary()["float_alt"], abs=30)
    assert f.summary()["float_start"] < free.summary()["float_start"]


def test_no_tow_means_no_tow_below_sea_level_too(calm, plan):
    f = fly_one(calm, plan({"hours": 1}, elevation=-420.0))
    assert f["climb"][:4].max() < 3  # its own slow start, not the 5 m/s of a tow


def test_helium_gets_a_heavy_balloon_off_the_ground(calm, plan):
    assert fly_one(calm, plan(payload_mass=15)).status == NEVER_LAUNCHED
    lifted = fly_one(calm, plan(payload_mass=15, helium_lift=12))
    assert lifted["alt"].max() > 3_000
    plain, helped = (fly_one(calm, plan(helium_lift=h)) for h in (0, 1))
    assert helped["alt"][20] > plain["alt"][20] + 100
    # Little of the helium is left at float.
    assert 0 < helped.summary()["float_alt"] - plain.summary()["float_alt"] < 500


def test_vent_brings_the_balloon_down(calm, plan):
    closed, vented = (fly_one(calm, plan(vent_flow=v, vent_altitude=12_000)) for v in (0.0, 0.1))
    assert vented["alt"].max() < closed["alt"].max() - 1_000


# ------------------------------------------------------------ chance and threads


def test_same_seed_same_flights_whatever_the_thread_count(calm, plan):
    mission = plan({"members": 12, "step_s": 20.0})
    rows = mission.rows(12)
    before = numba.get_num_threads()
    try:
        numba.set_num_threads(1)
        single = simulate.fly(rows, calm, 16, 20.0, 600.0, seed=3)
        numba.set_num_threads(before)
        many = simulate.fly(rows, calm, 16, 20.0, 600.0, seed=3)
    finally:
        numba.set_num_threads(before)
    other = simulate.fly(rows, calm, 16, 20.0, 600.0, seed=4)
    for a, b in zip(single, many):
        np.testing.assert_array_equal(a, b)
    assert not np.array_equal(many[1], other[1], equal_nan=True)


def test_nominal_flight_ignores_wind_error_and_seed(calm, plan):
    a, b = (run(plan({"members": 3, "seed": s, "step_s": 20.0}), calm) for s in (1, 2))
    np.testing.assert_array_equal(a.nominal["A"].samples, b.nominal["A"].samples)
    alone = run(plan({"step_s": 20.0}), calm, 0)
    np.testing.assert_array_equal(a.nominal["A"].samples, alone.nominal["A"].samples)
    assert a.nominal["A"].landing["lat"] == pytest.approx(35.0, abs=1e-9)  # the forecast wind is due east
    assert {f.landing["lat"] == 35.0 for f in a.members["A"] if f.landing} == {False}


def test_wind_error_has_the_asked_size_and_memory(plan):
    calm = Forecast.uniform(hours=36, start="2024-06-21T00:00Z", half_width=20)
    mission = plan(wind_error=4.0, wind_error_low=2.0, wind_error_hours=2.0, wind_error_depth=1500.0)
    rows = np.repeat(mission._row(mission.balloons[0]), 600)
    samples, *_ = simulate.fly(rows, calm, 9.0, 20.0, 600.0, seed=1)
    z = samples[0, :, 2]
    wind = samples[:, :, 4:6]  # 600 flights, u and v: 1200 independent numbers at any moment
    low, high = np.argmin(abs(z - 5_000)), np.argmax(z > 19_000)
    assert z[low] < 8_000
    assert wind[:, low].std() == pytest.approx(2.0, rel=0.08)
    assert wind[:, high:].std() == pytest.approx(4.0, rel=0.05)
    assert abs(wind[:, high:].mean()) < 0.3
    # At float only time passes: the correlation should fall as exp(-t / 2 h).
    for lag in (3, 6, 12):  # samples of 10 minutes
        a, b = wind[:, high + 6].ravel(), wind[:, high + 6 + lag].ravel()
        drift = abs(np.diff(z[high + 6:high + 7 + lag])).sum()
        expected = np.exp(-lag / 12 - drift / 1500)
        assert np.corrcoef(a, b)[0, 1] == pytest.approx(expected, abs=0.07)
    # Climbing changes it too, by exp(-height / 1500 m), so the error near the ground says nothing about float.
    for i in range(low, low + 4):
        expected = np.exp(-1 / 12 - (z[i + 1] - z[i]) / 1500)
        assert np.corrcoef(wind[:, i].ravel(), wind[:, i + 1].ravel())[0, 1] == pytest.approx(expected, abs=0.09)
    assert abs(np.corrcoef(wind[:, low].ravel(), wind[:, high].ravel())[0, 1]) < 0.1
    # East and north errors are independent.
    assert abs(np.corrcoef(wind[:, high, 0], wind[:, high, 1])[0, 1]) < 0.15


# ----------------------------------------------------------------------- replay


def test_replay_reproduces_a_free_flight_along_its_own_track(calm, plan, flight, track_of):
    state = replay(plan().base(plan().balloons[0]), calm, track_of(flight), 5.0)[0]
    warm = slice(30, None)  # replay starts with a warm balloon, a free flight with a cold one
    for field, tolerance in (("T_internal", 0.3), ("T_surface", 0.3), ("T_air", 0.05), ("pressure", 2.0), ("alt", 6.0)):
        column = engine.FIELDS.index(field)
        assert state[warm, column] == pytest.approx(flight[field][warm], abs=tolerance), field


def test_replay_fills_every_point_of_a_dense_or_sparse_track(calm, plan, flight, track_of):
    row = plan().base(plan().balloons[0])
    sparse = track_of(flight, every=30)
    assert np.isfinite(replay(row, calm, sparse)).all()
    dense = sparse.between(sparse.time[2], sparse.time[3])
    t = np.linspace(dense.time[0], dense.time[1], 4000)  # several fixes per step
    for name in ("lat", "lon", "alt"):
        setattr(dense, name, np.interp(t, dense.time, getattr(dense, name)))
    dense.time = t
    out = replay(row, calm, dense)[0]
    assert np.isfinite(out).all()
    assert out[:, 2] == pytest.approx(dense.alt, abs=10)


def test_spread_of_launch_time_moves_each_member(calm, plan):
    mission = plan({"spread": {"launch_time": Spread(half=600.0)}, "step_s": 20.0, "hours": 1})
    members = run(mission, calm, 30).members["A"]
    starts = np.array([f.launch for f in members]) - MORNING
    assert abs(starts).max() <= 600 and starts.std() == pytest.approx(600 / 3 ** 0.5, rel=0.3)


def test_a_balloon_warmed_in_the_sun_leaves_at_once(calm, plan):
    cold = fly_one(calm, plan({"hours": 1}, preheat=0))
    warm = fly_one(calm, plan({"hours": 1}, preheat=10))
    assert cold["T_internal"][0] == pytest.approx(cold["T_air"][0])
    assert warm["T_internal"][0] > warm["T_air"][0] + 10
    assert warm["alt"][3] > 1600 > cold["alt"][3]
