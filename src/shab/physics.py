"""The physics of a solar balloon, one small function per relation.

Everything here is plain scalar maths compiled by Numba. ``p`` is one row of parameters
(see ``params.py``). To change the physics, change the function that states it; nothing
else needs to know. ``docs/physics.md`` explains each choice and where it comes from.

Units are SI throughout. ``cosz`` is the cosine of the true solar zenith angle.
"""

from __future__ import annotations

import math

from numba import njit

G0 = 9.80665
R_AIR = 287.058
CP_AIR = 1003.8
SIGMA = 5.670374e-8
P0 = 101_325.0
EARTH_RADIUS = 6_371_229.0


# ------------------------------------------------------------------ atmosphere


@njit(cache=True)
def gravity(z):
    return G0 * (EARTH_RADIUS / (EARTH_RADIUS + z)) ** 2


@njit(cache=True)
def standard_atmosphere(z):
    """US Standard Atmosphere 1976 below 47 km: (temperature, pressure)."""
    h = EARTH_RADIUS * z / (EARTH_RADIUS + z)
    if h < 11_000.0:
        t = 288.15 - 0.0065 * h
        return t, P0 * (t / 288.15) ** 5.255876
    if h < 20_000.0:
        return 216.65, 22_632.06 * math.exp(-G0 * (h - 11_000.0) / (R_AIR * 216.65))
    if h < 32_000.0:
        t = 216.65 + 0.001 * (h - 20_000.0)
        return t, 5_474.889 * (t / 216.65) ** -34.16326
    t = 228.65 + 0.0028 * (h - 32_000.0)
    return t, 868.0187 * (t / 228.65) ** -12.20116


@njit(cache=True)
def viscosity(t):
    """Dynamic viscosity of air, Sutherland's law (Pa s)."""
    return 1.458e-6 * t * math.sqrt(t) / (t + 110.4)


@njit(cache=True)
def conductivity(t):
    """Thermal conductivity of air (W/m/K)."""
    return 0.0241 * (t / 273.15) ** 0.9


# ------------------------------------------------------------------------ sun


@njit(cache=True)
def sun(epoch, lat, lon):
    """(cos zenith, irradiance factor for the Earth-Sun distance).

    US Naval Observatory low-precision formulas, good to about 0.02 degrees.
    """
    d = epoch / 86_400.0 - 10_957.5  # days since 2000-01-01 12:00
    g = math.radians(357.529 + 0.98560028 * d)
    longitude = math.radians(280.459 + 0.98564736 * d + 1.915 * math.sin(g) + 0.020 * math.sin(2 * g))
    tilt = math.radians(23.439 - 3.6e-7 * d)
    distance = 1.00014 - 0.01671 * math.cos(g) - 0.00014 * math.cos(2 * g)
    right_ascension = math.atan2(math.cos(tilt) * math.sin(longitude), math.cos(longitude))
    sin_dec = math.sin(tilt) * math.sin(longitude)
    cos_dec = math.sqrt(1.0 - sin_dec * sin_dec)
    sidereal = math.radians((280.46061837 + 360.98564736629 * d) % 360.0 + lon)
    phi = math.radians(lat)
    cosz = math.sin(phi) * sin_dec + math.cos(phi) * cos_dec * math.cos(sidereal - right_ascension)
    return cosz, 1.0 / (distance * distance)


@njit(cache=True)
def slant_path(cosz):
    """Air mass at sea level for a sun above the horizon."""
    return math.sqrt(1229.0 + (614.0 * cosz) ** 2) - 614.0 * cosz


@njit(cache=True)
def air_mass(cosz, z, pressure, ground):
    """Air between the balloon and the sun, in sea-level vertical columns; infinite when the Earth is in the way.

    From float altitude the sun stays visible several degrees below the local horizontal.
    The beam then dips to a lowest point and climbs out again, so the path is twice the
    horizontal path from that lowest point, less the part behind the balloon.
    """
    if cosz >= 0.0:
        return pressure / P0 * slant_path(cosz)
    lowest = (EARTH_RADIUS + z) * math.sqrt(1.0 - cosz * cosz) - EARTH_RADIUS
    if lowest <= ground:
        return math.inf
    _, p_lowest = standard_atmosphere(lowest)
    _, p_here = standard_atmosphere(z)
    p_lowest *= pressure / p_here
    return (2.0 * p_lowest * slant_path(0.0) - pressure * slant_path(-cosz)) / P0


@njit(cache=True)
def transmittance(mass):
    """Fraction of the direct beam that survives (Kreith and Kreider)."""
    return 0.5 * (math.exp(-0.65 * mass) + math.exp(-0.095 * mass))


@njit(cache=True)
def legacy_zenith_cosine(cosz, z):
    """EarthSHAB moves the sun up by the horizon dip, which also shortens the air path."""
    dip = math.acos(6356.9 / (6356.9 + max(z, 0.0) / 1000.0))
    return math.cos(math.acos(cosz) - dip + math.radians(16.0 / 60.0 + 4.478885 / 60.0))


# ------------------------------------------------------------------ radiation


@njit(cache=True)
def absorbed_radiation(p, z, t_air, pressure, cosz, distance_factor, ground):
    """(sunlight absorbed, infrared absorbed) by the whole envelope in W, and the direct beam in W/m2."""
    area = math.pi * p.diameter ** 2
    legacy = p.legacy_physics > 0.5
    if legacy:
        cosz = legacy_zenith_cosine(cosz, z)
        mass = pressure / P0 * slant_path(cosz)
    else:
        mass = air_mass(cosz, z, pressure, ground)

    # The Earth fills this fraction of what the envelope sees.
    ratio = EARTH_RADIUS / (EARTH_RADIUS + max(z, 0.0))
    earth_view = 0.5 * (1.0 - math.sqrt(1.0 - ratio * ratio))

    top_of_atmosphere = p.solar_constant * distance_factor
    tau = transmittance(mass)
    above_cloud = z >= p.cloud_top
    direct = top_of_atmosphere * tau
    if legacy and cosz < 0.0:
        direct = 0.0
    if not above_cloud:
        direct *= 1.0 - p.cloud_fraction
    diffuse = 0.0
    if cosz > 0.0:
        diffuse = 0.5 * top_of_atmosphere * cosz * (1.0 - tau) / (1.0 - 1.4 * math.log(tau))
    if above_cloud:
        albedo = (1.0 - p.cloud_fraction) ** 2 * p.ground_albedo + p.cloud_fraction * p.cloud_albedo
    else:
        diffuse *= 1.0 - p.cloud_fraction
        albedo = (1.0 - p.cloud_fraction) * p.ground_albedo
    reflected = albedo * tau * top_of_atmosphere * cosz
    if not legacy:
        reflected = max(reflected, 0.0)
    sunlight = p.absorptivity * area * (
        0.25 * direct + (1.0 - earth_view) * diffuse + earth_view * reflected
    )

    # Infrared from below weakens with height because the air above the ground absorbs some of it.
    x = pressure / P0
    from_ground = 1.716 - 0.5 * (math.exp(-0.65 * x) + math.exp(-0.095 * x))
    radiating = p.ground_temperature
    if above_cloud and p.cloud_fraction > 0.0:
        cloud_t, _ = standard_atmosphere(p.cloud_top)
        radiating = radiating * (1.0 - p.cloud_fraction) + cloud_t * p.cloud_fraction
    earth_ir = from_ground * p.ground_emissivity * SIGMA * radiating ** 4
    # Infrared from above comes from the air overhead, so it thins out with pressure.
    if legacy:
        sky_ir = max(300.0 - 0.03 * z, p.sky_ir_floor)
    else:
        sky_ir = max(p.sky_emissivity * x ** 0.9 * SIGMA * t_air ** 4, p.sky_ir_floor)
    infrared = p.emissivity * area * (earth_view * earth_ir + (1.0 - earth_view) * sky_ir)
    return sunlight, infrared, direct


# ------------------------------------------------------------------ convection


@njit(cache=True)
def convection_outside(p, t_surface, t_air, pressure, g, v):
    """Heat transfer coefficient from the envelope to the atmosphere, W/m2/K.

    Free convection (the envelope is hot) blended with forced convection (the balloon moves
    vertically through the air; it drifts with the wind sideways). The forced formula is the
    one Will et al. measured on spheres in air.
    """
    film = 0.5 * (t_surface + t_air)
    k = conductivity(film)
    mu = viscosity(film)
    nu = mu * R_AIR * film / pressure
    prandtl = mu * CP_AIR / k
    rayleigh = prandtl * g * abs(t_surface - t_air) * p.diameter ** 3 / (film * nu * nu)
    if rayleigh < 1.5e8:
        free = 2.0 + 0.6 * rayleigh ** 0.25
    else:
        free = 0.1 * rayleigh ** 0.34

    legacy = p.legacy_physics > 0.5
    speed = max(v, 0.0) if legacy else abs(v)
    mu_air = viscosity(t_air)
    reynolds = pressure / (R_AIR * t_air) * speed * p.diameter / mu_air
    if legacy:
        # The second formula belongs above Re = 5e5; EarthSHAB uses it from 5e4, where it is negative.
        pr = (mu_air * CP_AIR / conductivity(t_air)) ** (1.0 / 3.0)
        forced = 2.0 + 0.47 * math.sqrt(reynolds) * pr if reynolds < 5e4 else (0.0262 * reynolds ** 0.8 - 615.0) * pr
        nusselt = max(free, forced)
    else:
        forced = 2.0 + 0.493 * math.sqrt(reynolds) + 0.0011 * reynolds
        nusselt = ((p.convection_free * free) ** 4 + (p.convection_forced * forced) ** 4) ** 0.25
    return nusselt * k / p.diameter


@njit(cache=True)
def convection_inside(p, t_surface, t_inside, t_air, pressure, g):
    """Heat transfer coefficient from the envelope to the internal air, W/m2/K."""
    film = 0.5 * (t_surface + t_inside)
    k = conductivity(film)
    mu = viscosity(film)
    rho = pressure / (R_AIR * film)
    if p.legacy_physics > 0.5:
        mu = mu / rho  # EarthSHAB used kinematic viscosity here, which counts density twice
        rho = pressure / (R_AIR * t_air)
    prandtl = viscosity(film) * CP_AIR / k
    drive = rho * rho * g * abs(t_surface - t_inside) * prandtl / (t_inside * mu * mu)
    return p.convection_inside * 0.13 * k * drive ** (1.0 / 3.0)


# -------------------------------------------------------------------- one step


@njit(cache=True)
def volume(p):
    return p.volume_factor * math.pi / 6.0 * p.diameter ** 3


@njit(cache=True)
def heat_step(p, dt, t_surface, t_inside, t_air, pressure, g, v, z, sunlight, infrared):
    """Advance the envelope and internal air temperatures by ``dt``.

    Both temperatures are solved together, implicitly: the thin film responds in a few
    seconds, and an explicit step would have to be shorter than that to stay stable.
    Returns (t_surface, t_inside, infrared lost, heat to atmosphere, heat to internal air).
    """
    area = math.pi * p.diameter ** 2
    to_air = convection_outside(p, t_surface, t_air, pressure, g, v) * area
    to_inside = convection_inside(p, t_surface, t_inside, t_air, pressure, g) * area
    film_capacity = p.envelope_mass * p.envelope_cp

    # Internal air. Its pressure follows the atmosphere, so rising cools it and sinking warms it.
    legacy = p.legacy_physics > 0.5
    inside_mass = pressure * volume(p) / (R_AIR * (t_air if legacy else t_inside))
    dlnp = -g * v / (R_AIR * t_air)  # relative pressure change per second
    source = p.expansion_cooling * R_AIR / CP_AIR * t_inside * dlnp
    gain = 1.0
    # The envelope stays full. If the air inside shrinks, outside air comes in through the mouth.
    shrinking = dlnp - (source + to_inside * (t_surface - t_inside) / (inside_mass * CP_AIR)) / t_inside
    if shrinking > 0.0 and p.mouth_inflow > 0.0:
        colder = p.mouth_inflow * (t_air - t_inside)
        gain = 1.0 / (1.0 + colder / t_inside)
        source = gain * (source + colder * dlnp)
    vent = p.vent_flow if z > p.vent_altitude else 0.0

    # Two linear equations for the new temperatures; T^4 is linearised about the old one.
    emit = p.emissivity * SIGMA * area
    a11 = film_capacity / dt + 4.0 * emit * t_surface ** 3 + to_air + to_inside
    a12 = -to_inside
    b1 = film_capacity / dt * t_surface + sunlight + infrared + 3.0 * emit * t_surface ** 4 + to_air * t_air
    couple = gain * to_inside / (inside_mass * CP_AIR)
    leak = gain * vent / inside_mass
    a21 = -couple
    a22 = 1.0 / dt + couple + leak
    b2 = t_inside / dt + source + leak * t_air
    det = a11 * a22 - a12 * a21
    new_surface = (b1 * a22 - a12 * b2) / det
    new_inside = (a11 * b2 - a21 * b1) / det
    return (
        new_surface,
        new_inside,
        emit * new_surface ** 4,
        to_air * (new_surface - t_air),
        to_inside * (new_surface - new_inside),
    )


@njit(cache=True)
def skin_extremes(p, t_surface, t_inside, t_air, pressure, g, v, sunlight, infrared, beam):
    """(hottest, coolest) skin temperature: the spot facing the sun and the shaded side.

    ``t_surface`` is an average. A film this thin carries no heat sideways, so each spot
    finds its own balance; the spots also warm each other by infrared across the inside.
    This is what a sensor taped to the skin should be compared with.
    """
    area = math.pi * p.diameter ** 2
    outside = convection_outside(p, t_surface, t_air, pressure, g, v)
    inside = convection_inside(p, t_surface, t_inside, t_air, pressure, g)
    across = p.emissivity / (2.0 - p.emissivity)
    emit = (p.emissivity + across) * SIGMA
    shared = (
        (sunlight + infrared) / area - 0.25 * p.absorptivity * beam
        + outside * t_air + inside * t_inside + across * SIGMA * t_surface ** 4
    )
    hot = cool = t_surface
    for _ in range(4):  # Newton's method
        hot -= (emit * hot ** 4 + (outside + inside) * hot - shared - p.absorptivity * beam) / (
            4.0 * emit * hot ** 3 + outside + inside)
        cool -= (emit * cool ** 4 + (outside + inside) * cool - shared) / (
            4.0 * emit * cool ** 3 + outside + inside)
    return hot, cool


@njit(cache=True)
def wind_error_size(p, z):
    """Forecast winds are worse in the stratosphere than near the ground."""
    w = min(max((z - 8_000.0) / 8_000.0, 0.0), 1.0)
    return (1.0 - w) * p.wind_error_low + w * p.wind_error


@njit(cache=True)
def wind_memory(p, seconds, climbed):
    """How much a wind error measured earlier still says here and now: 1 = all, 0 = nothing."""
    return math.exp(-seconds / (3600.0 * p.wind_memory_hours) - abs(climbed) / p.wind_memory_depth)


@njit(cache=True)
def remembered_wind(p, seconds, climbed, lat, wind_u, wind_v):
    """A measured wind error, carried to a later time and another height.

    Along the 2021 flights the GFS error turned clockwise at about the Coriolis frequency, as inertial waves do,
    and it differed a lot between layers a few hundred metres apart.
    """
    keep = wind_memory(p, seconds, climbed)
    angle = -2.0 * 7.292e-5 * math.sin(math.radians(lat)) * seconds
    c, s = keep * math.cos(angle), keep * math.sin(angle)
    return c * wind_u - s * wind_v, s * wind_u + c * wind_v


@njit(cache=True)
def net_lift(p, t_inside, t_air, pressure, g, launch_pressure):
    """Buoyancy minus weight, N.

    Helium added at launch mixes with the hot air and leaves through the mouth with it, so
    its lift falls in step with the air mass inside the envelope.
    """
    hot_air = pressure * volume(p) / R_AIR * (1.0 / t_air - 1.0 / t_inside)
    helium = p.helium_lift * pressure / launch_pressure
    return (hot_air + helium - p.envelope_mass - p.payload_mass) * g


@njit(cache=True)
def vertical_step(p, dt, v, lift, t_inside, t_air, pressure):
    """New vertical speed. Drag is implicit, so the step is stable however strong it is."""
    rho = pressure / (R_AIR * t_air)
    rho_inside = rho if p.legacy_physics > 0.5 else pressure / (R_AIR * t_inside)
    inertia = p.envelope_mass + p.payload_mass + (rho_inside + p.added_mass * rho) * volume(p)
    push = lift + inertia * v / dt
    cd = p.drag_ascent if push > 0.0 else p.drag_descent
    c = 0.5 * rho * cd * 0.25 * math.pi * p.diameter ** 2
    a = inertia / dt
    speed = (math.sqrt(a * a + 4.0 * c * abs(push)) - a) / (2.0 * c)
    return speed if push > 0.0 else -speed
