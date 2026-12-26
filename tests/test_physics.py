"""The physics against tables, almanacs and hand calculations, not against itself."""

import math

import numpy as np
import pytest

from shab import params
from shab import physics as ph
from shab.forecast import to_epoch

SIGMA = 5.670374e-8


def row(**values):
    return params.make(values)[0]


# ------------------------------------------------------------------ atmosphere


@pytest.mark.parametrize("z, t, p", [  # US Standard Atmosphere 1976, tables by geometric altitude
    (0, 288.150, 101_325), (5_000, 255.676, 54_048), (11_000, 216.774, 22_700),
    (20_000, 216.650, 5_529.3), (30_000, 226.509, 1_197.0), (40_000, 250.350, 287.14),
])
def test_standard_atmosphere_table(z, t, p):
    assert ph.standard_atmosphere(z) == (pytest.approx(t, abs=0.01), pytest.approx(p, rel=3e-4))


def test_standard_atmosphere_has_no_steps():
    z = np.arange(-400.0, 47_000.0, 10.0)
    t, p = np.array([ph.standard_atmosphere(x) for x in z]).T
    assert abs(np.diff(t)).max() < 0.07
    # Hydrostatic balance everywhere, including across the layer boundaries.
    rho = p / (ph.R_AIR * t)
    g = np.array([ph.gravity(x) for x in z])
    assert np.gradient(p, z)[1:-1] == pytest.approx(-(rho * g)[1:-1], rel=0.01)


def test_air_properties():
    assert ph.gravity(20_000) == pytest.approx(9.7452, abs=2e-4)
    assert ph.viscosity(288.15) == pytest.approx(1.7894e-5, rel=1e-3)
    assert ph.viscosity(216.65) == pytest.approx(1.4216e-5, rel=1e-3)
    assert ph.conductivity(288.15) == pytest.approx(0.02534, rel=5e-3)
    assert ph.conductivity(216.65) == pytest.approx(0.01952, rel=0.01)


# ------------------------------------------------------------------------- sun


def elevation(when, lat, lon):
    return 90 - math.degrees(math.acos(ph.sun(to_epoch(when), lat, lon)[0]))


def day(date, lat, lon, minutes=1.0):
    """(epoch, elevation) through the 24 hours that follow midnight UTC."""
    t = to_epoch(f"{date}T00:00Z") + np.arange(0, 1440, minutes) * 60
    return t, 90 - np.degrees(np.arccos([ph.sun(x, lat, lon)[0] for x in t]))


@pytest.mark.parametrize("date, lat, noon", [
    ("2024-03-20", 0.0, 89.85), ("2024-03-20", 40.0, 50.15), ("2024-06-20", 40.0, 73.44), ("2024-12-21", 40.0, 26.56),
    ("2024-12-21", -35.0, 78.44), ("2024-06-20", -35.0, 31.56), ("2024-06-20", 80.0, 33.44),
])
def test_noon_elevation_at_equinox_and_solstice(date, lat, noon):
    assert day(date, lat, 0.0)[1].max() == pytest.approx(noon, abs=0.05)


@pytest.mark.parametrize("date, lon, noon", [  # clock time of solar noon: longitude, and the equation of time
    ("2024-11-03", 0.0, "11:43:34"), ("2024-02-11", 0.0, "12:14:13"),
    ("2024-11-03", -105.0, "18:43:35"), ("2024-06-21", 135.0, "03:01:50"),
])
def test_time_of_solar_noon(date, lon, noon):
    t, up = day(date, 30.0, lon, minutes=0.25)
    assert t[up.argmax()] == pytest.approx(to_epoch(f"{date}T{noon}Z"), abs=30)


def test_declination_stays_within_the_tropics():
    t = to_epoch("2024-01-01T12:00Z") + 86_400 * np.arange(366)
    declination = np.degrees(np.arcsin([ph.sun(x, 90.0, 0.0)[0] for x in t]))  # its height above the pole's horizon
    assert declination.max() == pytest.approx(23.436, abs=0.01)
    assert declination.min() == pytest.approx(-23.436, abs=0.01)


@pytest.mark.parametrize("lat, lon, rise, set_", [  # published almanac times: upper limb, normal refraction
    (51.48, 0.0, "2024-06-21T03:43Z", "2024-06-21T20:21Z"),      # Greenwich
    (-33.87, 151.21, "2024-12-20T18:41Z", "2024-12-21T09:05Z"),  # Sydney
    (-36.85, 174.76, "2024-06-20T19:33Z", "2024-06-21T05:12Z"),  # Auckland, near the date line
])
def test_sunrise_and_sunset(lat, lon, rise, set_):
    for when, sign in ((rise, 1), (set_, -1)):
        assert elevation(when, lat, lon) == pytest.approx(-0.833, abs=0.25)
        assert sign * (elevation(to_epoch(when) + 600, lat, lon) - elevation(when, lat, lon)) > 1


def test_sun_does_not_care_how_longitude_is_written():
    for lon in (179.9, 0.0, -106.0):
        assert ph.sun(1.7e9, 20.0, lon)[0] == pytest.approx(ph.sun(1.7e9, 20.0, lon + 360)[0], abs=1e-9)
    assert ph.sun(1.7e9, 20.0, 180.0)[0] == pytest.approx(ph.sun(1.7e9, 20.0, -180.0)[0], abs=1e-9)


def test_polar_day_and_night():
    assert day("2024-06-21", 80.0, 20.0, 10)[1].min() > 13
    assert day("2024-12-21", 80.0, 20.0, 10)[1].max() < -13


def test_sunlight_is_strongest_in_january():
    assert ph.sun(to_epoch("2024-01-03T00:00Z"), 0, 0)[1] == pytest.approx(1 / 0.98331 ** 2, abs=5e-4)
    assert ph.sun(to_epoch("2024-07-05T05:00Z"), 0, 0)[1] == pytest.approx(1 / 1.01673 ** 2, abs=5e-4)


# -------------------------------------------------------------- air and sunlight


def test_air_mass_known_values():
    assert ph.air_mass(1.0, 0.0, ph.P0, 0.0) == pytest.approx(1.0, abs=1e-3)
    assert ph.air_mass(0.5, 0.0, ph.P0, 0.0) == pytest.approx(2.0, abs=0.01)  # sun 30 degrees up
    assert 33 < ph.air_mass(0.0, 0.0, ph.P0, 0.0) < 39                        # published values: 35 to 38
    assert ph.air_mass(1.0, 20_000, 5_529.0, 0.0) == pytest.approx(5_529 / ph.P0, rel=1e-3)


def test_air_mass_grows_smoothly_as_the_sun_sinks_below_the_horizontal():
    z, (_, p) = 20_000.0, ph.standard_atmosphere(20_000.0)
    horizon = -math.sqrt(1 - (ph.EARTH_RADIUS / (ph.EARTH_RADIUS + z)) ** 2)  # 4.5 degrees down
    mass = np.array([ph.air_mass(c, z, p, 0.0) for c in np.linspace(0.02, horizon + 1e-5, 400)])
    assert (np.diff(mass) > 0).all()
    assert abs(ph.air_mass(1e-9, z, p, 0.0) - ph.air_mass(-1e-9, z, p, 0.0)) < 1e-4
    assert mass[-1] == pytest.approx(2 * 35, rel=0.05)  # grazing the ground: the whole way in and out
    assert ph.air_mass(horizon - 1e-4, z, p, 0.0) == math.inf


def absorbed(p, z, cosz, ground=0.0, t_air=None):
    t, pressure = ph.standard_atmosphere(z)
    return ph.absorbed_radiation(p, z, t_air or t, pressure, cosz, 1.0, ground)


def test_overhead_sun_at_the_ground():
    # Clear sky, sun overhead: about 900 to 1050 W/m2 direct (ASTM and Kreith).
    _, _, direct = absorbed(row(), 0.0, 1.0)
    assert 900 < direct < 1050


def test_above_the_air_a_black_sphere_sees_the_bare_sun_and_a_warm_earth():
    p = row(absorptivity=1.0, emissivity=1.0, ground_albedo=0.0, sky_ir_floor=0.0, diameter=2.0)
    sun, infrared, _ = absorbed(p, 60_000.0, 1.0)
    assert sun == pytest.approx(1361 * math.pi, rel=2e-3)  # pi r^2 catches the beam
    view = 0.5 * (1 - math.sqrt(1 - (6371 / 6431) ** 2))
    leaving = 0.716 * 0.95 * SIGMA * 293 ** 4               # about 285 W/m2 leaves the top of the air
    assert infrared == pytest.approx(leaving * view * 4 * math.pi, rel=0.01)


def test_sunlight_after_sunset():
    p = row()
    _, noon_beam = absorbed(p, 20_000.0, 1.0)[::2]
    for degrees, z, lit in ((-2, 20_000.0, True), (-2, 0.0, False), (-7, 20_000.0, False), (-60, 20_000.0, False)):
        sun, infrared, beam = absorbed(p, z, math.sin(math.radians(degrees)))
        assert (sun > 0) == (beam > 0) == lit
        assert infrared > 0
        assert beam < 0.6 * noon_beam


def test_sunlight_fades_without_jumps_at_float_altitude():
    p = row()
    sun = np.array([absorbed(p, 20_000.0, c)[0] for c in np.linspace(0.3, -0.12, 500)])
    assert (np.diff(sun) <= 1e-9).all()
    assert abs(np.diff(sun)).max() < 0.02 * sun[0]


def test_clouds_shade_below_and_brighten_above():
    clear, cloudy = row(), row(cloud_fraction=0.8, cloud_top=3000)
    assert absorbed(cloudy, 1_000.0, 0.7)[0] < 0.4 * absorbed(clear, 1_000.0, 0.7)[0]
    assert absorbed(cloudy, 15_000.0, 0.7)[0] > 1.1 * absorbed(clear, 15_000.0, 0.7)[0]
    assert absorbed(cloudy, 15_000.0, 0.7)[1] < absorbed(clear, 15_000.0, 0.7)[1]  # cloud tops are colder


# ------------------------------------------------------------------ convection


def outside(p, t_surface, t_air, z, v):
    _, pressure = ph.standard_atmosphere(z)
    return ph.convection_outside(p, t_surface, t_air, pressure, ph.gravity(z), v)


def test_convection_limits():
    plain = row(convection_free=1.0, convection_forced=0.0)
    # No temperature difference and no motion leaves conduction from a sphere: Nu = 2.
    assert outside(plain, 250.0, 250.0, 0.0, 0.0) * 6 / ph.conductivity(250.0) == pytest.approx(2.0)
    # 6 m sphere, 30 K warmer than sea-level air, by hand: Gr = 9.81 * 30 / 288 * 6^3 / (1.461e-5)^2 = 1.034e12,
    # Ra = 0.71 Gr, Nu = 0.1 Ra^0.34 = 1082.
    assert outside(plain, 303.0, 273.0, 0.0, 0.0) == pytest.approx(0.0253 * 1082 / 6, rel=0.01)
    # Forced part at Re = 1e5: 2 + 0.493 * 316 + 110 = 268.
    windy = row(convection_free=0.1, convection_forced=1.0, diameter=1.0)
    v = 1e5 * ph.viscosity(288.15) * ph.R_AIR * 288.15 / ph.P0
    assert outside(windy, 288.15, 288.15, 0.0, v) == pytest.approx(268 * ph.conductivity(288.15), rel=2e-3)


def test_convection_does_not_depend_on_the_sign_of_motion_or_temperature():
    p = row()
    assert outside(p, 260.0, 250.0, 9_000.0, 2.0) == outside(p, 260.0, 250.0, 9_000.0, -2.0)
    assert outside(p, 260.0, 250.0, 9_000.0, 0.0) == pytest.approx(outside(p, 250.0, 260.0, 9_000.0, 0.0), rel=1e-12)


def test_convection_switch_between_laminar_and_turbulent():
    """The two published free-convection formulas do not quite meet at Ra = 1.5e8; the step must stay that small."""
    p = row(diameter=1.0, convection_forced=0.0)
    warmth = np.linspace(1.0, 60.0, 3000)
    h = np.array([outside(p, 217.0 + d, 217.0, 15_000.0, 0.0) for d in warmth])
    ratio = h[1:] / h[:-1]
    assert ratio.max() < 1.02 and ratio.min() > 0.86
    assert (ratio < 1).sum() == 1  # rising everywhere except at the switch


def test_inside_convection_follows_the_cube_root():
    p, (_, pressure) = row(), ph.standard_atmosphere(20_000.0)
    h = [ph.convection_inside(p, 300.0 + d, 300.0 - d, 217.0, pressure, 9.8) for d in (0.0, 1.0, 8.0)]
    assert h[0] == 0
    assert h[2] / h[1] == pytest.approx(2.0, rel=0.03)


# ----------------------------------------------------------------- temperatures


def settle(p, z, cosz, v=0.0, dt=5.0, hours=3):
    """Hold a balloon at one height until its temperatures stop changing."""
    t_air, pressure = ph.standard_atmosphere(z)
    g = ph.gravity(z)
    sun, infrared, beam = ph.absorbed_radiation(p, z, t_air, pressure, cosz, 1.0, 0.0)
    surface = inside = t_air
    for _ in range(int(hours * 3600 / dt)):
        surface, inside, *lost = ph.heat_step(p, dt, surface, inside, t_air, pressure, g, v, z, sun, infrared)
    return surface, inside, sun, infrared, lost, ph.skin_extremes(p, surface, inside, t_air, pressure, g, v, sun, infrared, beam)


def test_heat_balances_at_steady_float():
    surface, inside, sun, infrared, (emitted, to_air, to_inside), (hot, cool) = settle(row(), 20_000.0, 0.8)
    assert sun + infrared == pytest.approx(emitted + to_air + to_inside, rel=1e-6)
    assert to_inside == pytest.approx(0.0, abs=1e-3 * sun)
    assert inside == pytest.approx(surface, abs=0.1)
    assert 290 < inside < 330  # far above the 217 K outside, and below what softens the film
    assert hot - 273.15 > 60 and surface - cool > 10


def test_without_air_or_sun_the_skin_takes_the_radiative_temperature():
    p = row(convection_free=0.1, convection_forced=0.0)
    surface, *_ = settle(p, 45_000.0, -1.0, hours=6)
    t_air, pressure = ph.standard_atmosphere(45_000.0)
    _, infrared, _ = ph.absorbed_radiation(p, 45_000.0, t_air, pressure, -1.0, 1.0, 0.0)
    # Air at 1.5 hPa carries little heat, so 4th-power radiation alone comes within a few kelvin.
    assert surface == pytest.approx((infrared / (p["emissivity"] * SIGMA * math.pi * 36)) ** 0.25, abs=6)


@pytest.mark.parametrize("emissivity", [0.1, 0.92])
def test_the_sunlit_spot_is_in_balance(emissivity):
    """At the spot facing the sun: beam + shared heat = radiation both ways + convection both ways."""
    p, z = row(emissivity=emissivity), 20_000.0
    surface, inside, sun, infrared, _, (hot, cool) = settle(p, z, 0.8)
    t_air, pressure = ph.standard_atmosphere(z)
    out, into = outside(p, surface, t_air, z, 0.0), ph.convection_inside(p, surface, inside, t_air, pressure, ph.gravity(z))
    beam, across = absorbed(p, z, 0.8)[2], emissivity / (2 - emissivity) * SIGMA
    everywhere = (sun + infrared) / (math.pi * 36) - 0.25 * p["absorptivity"] * beam
    for spot, light in ((hot, p["absorptivity"] * beam), (cool, 0.0)):
        gained = everywhere + light + across * (surface ** 4 - spot ** 4)
        lost = emissivity * SIGMA * spot ** 4 + out * (spot - t_air) + into * (spot - inside)
        assert gained == pytest.approx(lost, abs=1.0)  # of about 1300 W/m2


def test_skin_without_sun_has_one_temperature():
    p, (t_air, pressure) = row(), ph.standard_atmosphere(20_000.0)
    hot, cool = ph.skin_extremes(p, 250.0, 250.0, t_air, pressure, 9.8, 0.0, 0.0, 5e3, 0.0)
    assert hot == pytest.approx(cool)


def test_the_film_heat_is_accounted_for_step_by_step():
    p, dt = row(), 5.0
    t_air, pressure = ph.standard_atmosphere(8_000.0)
    surface, inside = 270.0, 262.0
    for _ in range(50):
        new, new_inside, emitted, to_air, to_inside = ph.heat_step(
            p, dt, surface, inside, t_air, pressure, 9.78, 2.0, 8_000.0, 40_000.0, 25_000.0)
        stored = p["envelope_mass"] * p["envelope_cp"] * (new - surface) / dt
        assert stored == pytest.approx(65_000.0 - emitted - to_air - to_inside, abs=0.02 * 65_000)
        surface, inside = new, new_inside


def test_rising_air_cools_at_the_dry_adiabatic_rate():
    p = row(mouth_inflow=0.0)
    p["convection_inside"] = 0.0  # insulate the internal air
    z, t_inside, dt = 5_000.0, 300.0, 1.0
    for _ in range(100):  # 500 m up
        t_air, pressure = ph.standard_atmosphere(z)
        _, t_inside, *_ = ph.heat_step(p, dt, 300.0, t_inside, t_air, pressure, ph.gravity(z), 5.0, z, 0.0, 0.0)
        z += 5.0 * dt
    p0, p1 = (ph.standard_atmosphere(x)[1] for x in (5_000.0, 5_500.0))
    assert t_inside == pytest.approx(300.0 * (p1 / p0) ** (ph.R_AIR / ph.CP_AIR), abs=0.02)
    p["expansion_cooling"] = 0.0
    assert ph.heat_step(p, dt, 300.0, 300.0, t_air, pressure, 9.8, 5.0, z, 0.0, 0.0)[1] == pytest.approx(300.0)


def test_outside_air_mixes_in_through_the_mouth_while_sinking():
    p = row()
    p["convection_inside"] = 0.0
    z, inside, v, dt = 15_000.0, 260.0, -3.0, 0.5
    t_air, pressure = ph.standard_atmosphere(z)
    dlnp = 9.8 * 3.0 * dt / (ph.R_AIR * t_air)
    _, new, *_ = ph.heat_step(p, dt, inside, inside, t_air, pressure, 9.8, v, z, 0.0, 0.0)
    # Bookkeeping by hand: squeeze the air, then top the envelope up with outside air. Mass is pV/RT.
    before, squeezed = 1 / inside, inside * (1 + ph.R_AIR / ph.CP_AIR * dlnp)
    after = (1 + dlnp) / new
    added = after - before
    assert added > 0
    assert new == pytest.approx((before * squeezed + added * t_air) / after, abs=2e-4)
    assert t_air < new < squeezed


def test_venting_pulls_the_inside_towards_the_outside():
    p = row(vent_flow=0.05, vent_altitude=10_000)
    t_air, pressure = ph.standard_atmosphere(15_000.0)
    p["convection_inside"] = 0.0
    step = lambda z: ph.heat_step(p, 10.0, 290.0, 290.0, t_air, pressure, 9.8, 0.0, z, 0.0, 0.0)[1]  # noqa: E731
    mass = pressure * ph.volume(p) / (ph.R_AIR * 290.0)
    assert step(15_000.0) - 290.0 == pytest.approx((t_air - 290.0) * 0.05 * 10 / mass, rel=0.1)
    assert step(9_000.0) == pytest.approx(290.0)


# ------------------------------------------------------------------------ forces


def test_neutral_lift():
    """A 6 m sphere at sea level holds 138.5 kg of cold air; hot air at 288.15 K / (1 - m / 138.5) just floats."""
    p = row(volume_factor=1.0, envelope_mass=2.0, payload_mass=0.7)
    neutral = 288.15 / (1 - 2.7 / 138.54)
    assert ph.net_lift(p, neutral, 288.15, ph.P0, 9.8, ph.P0) == pytest.approx(0.0, abs=0.02)
    assert ph.net_lift(p, neutral + 1, 288.15, ph.P0, 9.8, ph.P0) > 1
    assert ph.net_lift(p, 288.15, 288.15, ph.P0, 9.8, ph.P0) == pytest.approx(-2.7 * 9.8)


def test_helium_lift_fades_with_pressure():
    p, bare = row(helium_lift=1.5), row()
    extra = [ph.net_lift(p, 300.0, 280.0, x, 9.8, 85_000.0) - ph.net_lift(bare, 300.0, 280.0, x, 9.8, 85_000.0)
             for x in (85_000.0, 8_500.0)]
    assert extra == pytest.approx([1.5 * 9.8, 0.15 * 9.8])


@pytest.mark.parametrize("lift, cd", [(20.0, 1.5), (-20.0, 0.5)])
def test_terminal_speed(lift, cd):
    p, (t_air, pressure) = row(drag_ascent=1.5, drag_descent=0.5), ph.standard_atmosphere(10_000.0)
    v = 0.0
    for _ in range(60):
        v = ph.vertical_step(p, 5.0, v, lift, 290.0, t_air, pressure)
    speed = math.sqrt(2 * 20.0 / (pressure / (ph.R_AIR * t_air) * cd * math.pi * 9))
    assert v == pytest.approx(math.copysign(speed, lift), rel=1e-6)


def test_first_moments_of_ascent_follow_newton():
    p = row(added_mass=0.5, volume_factor=1.0)
    v = ph.vertical_step(p, 0.01, 0.0, 10.0, 300.0, 288.15, ph.P0)
    inertia = 2.7 + 138.54 * (288.15 / 300 + 0.5)
    assert v == pytest.approx(10.0 / inertia * 0.01, rel=1e-3)


def test_wind_error_size_grows_with_height():
    p = row(wind_error=4.0, wind_error_low=2.0)
    assert [ph.wind_error_size(p, z) for z in (0.0, 8_000.0, 12_000.0, 16_000.0, 30_000.0)] == [2, 2, 3, 4, 4]
