"""The compiled flight loop: many balloons at once, one per CPU thread.

``fly`` integrates whole flights. ``follow`` runs only the thermal model along a measured
track, which separates temperature errors from trajectory errors. Both take rows of
parameters (``params.DTYPE``) and a ``forecast.Grid``.
"""

from __future__ import annotations

import math
import threading

import numpy as np
from numba import njit, prange

from . import physics as ph

# Columns of every recorded sample.
FIELDS = (
    "lat", "lon", "alt", "climb", "wind_u", "wind_v",
    "T_surface", "T_internal", "T_air", "pressure",
    "q_sun", "q_ir_in", "q_ir_out", "q_air", "q_internal", "net_lift",
    "T_skin_hot", "T_skin_cool",
)
NF = len(FIELDS)

FLYING, LANDED, LEFT_AREA, FORECAST_ENDED, NEVER_LAUNCHED = 0, 1, 2, 3, 4
STATUS_TEXT = {
    FLYING: "still flying when the simulation ended",
    LANDED: "landed",
    LEFT_AREA: "drifted out of the forecast area",
    FORECAST_ENDED: "forecast ended before landing",
    NEVER_LAUNCHED: "never became buoyant",
}
LANDING_FIELDS = ("time", "lat", "lon", "alt", "speed")
# Where a flight begins when the balloon is already in the air; ``time`` = nan means from its launch.
# ``wind_u`` and ``wind_v`` are how much the wind there was measured to differ from the forecast, nan if it was not.
START = np.dtype([(name, np.float64) for name in (
    "time", "lat", "lon", "alt", "climb", "T_surface", "T_internal", "wind_u", "wind_v", "towed")])
LOCK = threading.Lock()  # hold while calling fly or follow: some Numba thread layers abort when two callers overlap


@njit(cache=True)
def bracket(axis, x, hint):
    """Index i with axis[i] <= x < axis[i+1], starting from a nearby guess."""
    i = min(max(hint, 0), len(axis) - 2)
    while i > 0 and x < axis[i]:
        i -= 1
    while i < len(axis) - 2 and x >= axis[i + 1]:
        i += 1
    return i


@njit(cache=True)
def corner_mean(data, it, iy, ix, k, f, wt, wy, wx):
    """One field on one pressure level, linear in time, latitude and longitude."""
    total = 0.0
    for a in range(2):
        w_a = wt if a else 1.0 - wt
        for b in range(2):
            w_b = w_a * (wy if b else 1.0 - wy)
            total += w_b * (
                (1.0 - wx) * data[it + a, iy + b, ix, k, f] + wx * data[it + a, iy + b, ix + 1, k, f]
            )
    return total


@njit(cache=True)
def inside_grid(grid, t, lat, lon):
    y = (lat - grid.lat0) / grid.dlat
    x = (lon - grid.lon0) / grid.dlon
    return 0.0 <= y <= grid.nlat - 1 and 0.0 <= x <= grid.nlon - 1


@njit(cache=True)
def weather(grid, t, lat, lon, z, it, k):
    """(u, v, temperature, pressure, time index, level index) at a point.

    Interpolates along pressure surfaces, then linearly in height between the two that
    bracket the balloon. ``it`` and ``k`` are the previous indices; a balloon moves so
    little per step that they are nearly always still right.
    """
    it = bracket(grid.times, t, it)
    wt = min(max((t - grid.times[it]) / (grid.times[it + 1] - grid.times[it]), 0.0), 1.0)
    y = min(max((lat - grid.lat0) / grid.dlat, 0.0), grid.nlat - 1.000001)
    x = min(max((lon - grid.lon0) / grid.dlon, 0.0), grid.nlon - 1.000001)
    iy, ix = int(y), int(x)
    wy, wx = y - iy, x - ix
    data, top = grid.data, len(grid.lnp) - 2

    k = min(max(k, 0), top)
    low = corner_mean(data, it, iy, ix, k, 0, wt, wy, wx)
    high = corner_mean(data, it, iy, ix, k + 1, 0, wt, wy, wx)
    while z < low and k > 0:
        k -= 1
        high = low
        low = corner_mean(data, it, iy, ix, k, 0, wt, wy, wx)
    while z >= high and k < top:
        k += 1
        low = high
        high = corner_mean(data, it, iy, ix, k + 1, 0, wt, wy, wx)

    w = (z - low) / (high - low)
    lnp = (1.0 - w) * grid.lnp[k] + w * grid.lnp[k + 1]  # extrapolates past either end
    w = min(max(w, 0.0), 1.0)
    u = (1.0 - w) * corner_mean(data, it, iy, ix, k, 1, wt, wy, wx) + w * corner_mean(data, it, iy, ix, k + 1, 1, wt, wy, wx)
    v = (1.0 - w) * corner_mean(data, it, iy, ix, k, 2, wt, wy, wx) + w * corner_mean(data, it, iy, ix, k + 1, 2, wt, wy, wx)
    temp = (1.0 - w) * corner_mean(data, it, iy, ix, k, 3, wt, wy, wx) + w * corner_mean(data, it, iy, ix, k + 1, 3, wt, wy, wx)
    return u, v, temp, math.exp(lnp), it, k


@njit(cache=True)
def terrain(grid, lat, lon):
    y = min(max((lat - grid.lat0) / grid.dlat, 0.0), grid.nlat - 1.000001)
    x = min(max((lon - grid.lon0) / grid.dlon, 0.0), grid.nlon - 1.000001)
    iy, ix = int(y), int(x)
    wy, wx = y - iy, x - ix
    o = grid.orog
    return (1 - wy) * ((1 - wx) * o[iy, ix] + wx * o[iy, ix + 1]) + wy * ((1 - wx) * o[iy + 1, ix] + wx * o[iy + 1, ix + 1])


@njit(cache=True)
def air_at(p, grid, t, lat, lon, z, it, k):
    """Weather with this balloon's choices applied."""
    u, v, temp, pressure, it, k = weather(grid, t, lat, lon, z, it, k)
    if p.use_forecast_air < 0.5:
        temp, pressure = ph.standard_atmosphere(z)
    return u, v, temp + p.air_temperature_offset, pressure, it, k


@njit(cache=True)
def held_in_the_sun(p, dt, seconds, t, lat, lon, z, t_air, pressure):
    """(surface, internal) temperature of a balloon that filled with outside air and then stood on the ground."""
    g = ph.gravity(z)
    cosz, distance = ph.sun(t, lat, lon)
    sunlight, infrared, _ = ph.absorbed_radiation(p, z, t_air, pressure, cosz, distance, z)
    t_surface = t_inside = t_air
    for _ in range(int(seconds / dt)):
        t_surface, t_inside, _, _, _ = ph.heat_step(p, dt, t_surface, t_inside, t_air, pressure, g, 0.0, z, sunlight, infrared)
    return t_surface, t_inside


@njit(cache=True)
def fly_one(p, start, grid, dt, max_seconds, every, seed, out, landing):
    """Fly one balloon. Fills ``out[sample, field]`` and ``landing``; returns a status code."""
    np.random.seed(seed)
    t, lat, lon, z, v = p.launch_time, p.launch_lat, p.launch_lon, p.launch_elevation, 0.0
    has_terrain = grid.orog.size > 0
    # GFS terrain is smooth, so near the launch site trust the stated elevation instead.
    site_error = p.launch_elevation - terrain(grid, lat, lon) if has_terrain else 0.0
    ground = p.launch_elevation
    it = k = 0
    _, _, t_air, launch_pressure, it, k = air_at(p, grid, t, lat, lon, z, it, k)
    t_surface = t_inside = t_air
    err_u, err_v = np.random.normal(), np.random.normal()  # in units of the typical error
    err_age = 0.0
    towed = p.tow_altitude > max(z, 0.0)  # 0 means no tow, also at a site below sea level
    airborne = towed
    wind_measured = not math.isnan(start.wind_u)
    if not math.isnan(start.time):
        t, lat, lon, z, v = start.time, start.lat, start.lon, start.alt, start.climb
        t_surface, t_inside = start.T_surface, start.T_internal
        airborne, towed = True, start.towed > 0.5
    elif not towed:
        t_surface, t_inside = held_in_the_sun(p, dt, 60.0 * p.preheat, t, lat, lon, z, t_air, launch_pressure)
    steps, stride = int(max_seconds / dt), max(int(round(every / dt)), 1)

    for n in range(steps + 1):
        if t > grid.times[-1]:
            return FORECAST_ENDED if airborne else NEVER_LAUNCHED
        if not inside_grid(grid, t, lat, lon):
            return LEFT_AREA

        u, w, t_air, pressure, it, k = air_at(p, grid, t, lat, lon, z, it, k)
        if airborne and (p.wind_error > 0.0 or p.wind_error_low > 0.0):
            # The error drifts as time passes and as the balloon moves to other layers.
            err_age += dt / (3600.0 * p.wind_error_hours) + abs(v) * dt / p.wind_error_depth
            if err_age > 0.02:
                keep = math.exp(-err_age)
                kick = math.sqrt(1.0 - keep * keep)
                err_u = keep * err_u + kick * np.random.normal()
                err_v = keep * err_v + kick * np.random.normal()
                err_age = 0.0
            size = ph.wind_error_size(p, z)
            if wind_measured:
                known = ph.wind_memory(p, t - start.time, z - start.alt)
                size *= math.sqrt(1.0 - known * known)  # what was measured is no longer uncertain
            u += size * err_u
            w += size * err_v
        if wind_measured:
            du, dv = ph.remembered_wind(p, t - start.time, z - start.alt, lat, start.wind_u, start.wind_v)
            u += du
            w += dv
        g = ph.gravity(z)
        cosz, distance = ph.sun(t, lat, lon)
        sunlight, infrared, beam = ph.absorbed_radiation(p, z, t_air, pressure, cosz, distance, ground)
        new_surface, new_inside, ir_out, q_air, q_inside = ph.heat_step(
            p, dt, t_surface, t_inside, t_air, pressure, g, v, z, sunlight, infrared
        )
        if n % stride == 0:
            row = out[n // stride]
            row[0], row[1], row[2], row[3] = lat, lon, z, v
            row[4], row[5] = (u, w) if airborne else (0.0, 0.0)
            row[6], row[7], row[8], row[9] = t_surface, t_inside, t_air, pressure
            row[10], row[11], row[12], row[13], row[14] = sunlight, infrared, ir_out, q_air, q_inside
            row[15] = ph.net_lift(p, t_inside, t_air, pressure, g, launch_pressure)
            row[16], row[17] = ph.skin_extremes(p, t_surface, t_inside, t_air, pressure, g, v, sunlight, infrared, beam)

        if towed:
            # The envelope hangs empty until the tow balloon bursts, then fills with outside air.
            v, t_surface, t_inside = p.tow_speed, new_surface, t_air
            towed = z < p.tow_altitude
        else:
            t_surface, t_inside = new_surface, new_inside
            lift = ph.net_lift(p, t_inside, t_air, pressure, g, launch_pressure)
            v = ph.vertical_step(p, dt, v, lift, t_inside, t_air, pressure)
        if not airborne:
            if v > 0.0:
                airborne = True
            else:
                v = 0.0
        z += v * dt
        t += dt
        if airborne:
            r = ph.EARTH_RADIUS + z
            lat += math.degrees(w * dt / r)
            lon += math.degrees(u * dt / (r * math.cos(math.radians(lat))))
            if has_terrain:
                away = (lat - p.launch_lat) ** 2 + (lon - p.launch_lon) ** 2
                ground = terrain(grid, lat, lon) + site_error * math.exp(-away / 0.01)
            if z <= ground and v < 0.0:
                landing[0], landing[1], landing[2], landing[3], landing[4] = t, lat, lon, ground, v
                return LANDED
    return FLYING if airborne else NEVER_LAUNCHED


@njit(parallel=True, cache=True)
def fly(params, starts, grid, dt, max_seconds, every, seeds, out, landing, status):
    """Fly every row of ``params``. Results do not depend on the number of threads."""
    for i in prange(len(params)):
        status[i] = fly_one(params[i], starts[i], grid, dt, max_seconds, every, seeds[i], out[i], landing[i])


@njit(cache=True)
def follow_one(p, grid, dt, track_t, track_lat, track_lon, track_z, track_v, ground, out):
    """Temperatures along a measured track, sampled at the track's own times."""
    it = k = 0
    j = 0
    t = track_t[0]
    _, _, t_air, launch_pressure, it, k = air_at(p, grid, t, track_lat[0], track_lon[0], track_z[0], it, k)
    t_surface, t_inside = held_in_the_sun(p, dt, 60.0 * p.preheat, t, track_lat[0], track_lon[0], track_z[0], t_air, launch_pressure)
    now = track_t[0]
    while j < len(track_t):
        i = bracket(track_t, now, j - 1)
        span = track_t[i + 1] - track_t[i]
        w = min(max((now - track_t[i]) / span, 0.0), 1.0)
        z = (1 - w) * track_z[i] + w * track_z[i + 1]
        lat = (1 - w) * track_lat[i] + w * track_lat[i + 1]
        lon = (1 - w) * track_lon[i] + w * track_lon[i + 1]
        v = (1 - w) * track_v[i] + w * track_v[i + 1]
        u, vv, t_air, pressure, it, k = air_at(p, grid, now, lat, lon, z, it, k)
        g = ph.gravity(z)
        cosz, distance = ph.sun(now, lat, lon)
        sunlight, infrared, beam = ph.absorbed_radiation(p, z, t_air, pressure, cosz, distance, ground)
        new_surface, new_inside, ir_out, q_air, q_inside = ph.heat_step(
            p, dt, t_surface, t_inside, t_air, pressure, g, v, z, sunlight, infrared
        )
        while j < len(track_t) and now >= track_t[j] - 0.5 * dt:
            row = out[j]
            row[0], row[1], row[2], row[3], row[4], row[5] = lat, lon, z, v, u, vv
            row[6], row[7], row[8], row[9] = t_surface, t_inside, t_air, pressure
            row[10], row[11], row[12], row[13], row[14] = sunlight, infrared, ir_out, q_air, q_inside
            row[15] = ph.net_lift(p, t_inside, t_air, pressure, g, launch_pressure)
            row[16], row[17] = ph.skin_extremes(p, t_surface, t_inside, t_air, pressure, g, v, sunlight, infrared, beam)
            j += 1
        t_surface, t_inside = new_surface, new_inside
        now += dt


@njit(parallel=True, cache=True)
def follow(params, grid, dt, track_t, track_lat, track_lon, track_z, track_v, ground, out):
    for i in prange(len(params)):
        follow_one(params[i], grid, dt, track_t, track_lat, track_lon, track_z, track_v, ground, out[i])
