"""Weather forecasts: one in-memory layout, whatever file they came from.

``Forecast`` holds wind, temperature and height on pressure levels, ordered
``[time, lat, lon, level, field]`` so that everything a balloon needs at one place
and time sits together in memory. ``Forecast.load`` reads

* files written by ``write_forecast`` (what ``shab download`` saves),
* the older EarthSHAB GFS files (``hgtprs``/``ugrdprs``/``vgrdprs``/``tmpprs``), and
* ERA5 pressure-level files (``z``/``u``/``v``/``t``), old and new CDS layouts.
"""

from __future__ import annotations

import sys
import threading
from collections import namedtuple
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import netCDF4
import numpy as np

G0 = 9.80665
R_AIR = 287.058
EARTH_RADIUS = 6_371_229.0  # the sphere GFS uses

# What the compiled kernels see. Heights are geometric metres above sea level.
Grid = namedtuple("Grid", "times lat0 dlat nlat lon0 dlon nlon lnp data orog")
Z, U, V, T = 0, 1, 2, 3  # last axis of Grid.data
NETCDF = threading.Lock()  # the NetCDF library crashes when two threads use it, even on different files

_NAMES = {
    "time": ("time", "valid_time"),
    "level": ("level", "lev", "pressure_level", "isobaricInhPa"),
    "lat": ("latitude", "lat"),
    "lon": ("longitude", "lon"),
    "height": ("gh", "hgtprs"),
    "geopotential": ("z",),
    "u": ("u", "ugrdprs"),
    "v": ("v", "vgrdprs"),
    "t": ("t", "tmpprs"),
    "orog": ("orog",),
}


class ForecastError(ValueError):
    """The forecast file is missing, unreadable, or does not cover the request."""


def to_epoch(when) -> float:
    """Seconds since 1970 UTC, from an ISO string, datetime, or number. Naive means UTC."""
    if isinstance(when, (int, float, np.integer, np.floating)):
        return float(when)
    if isinstance(when, str):
        when = datetime.fromisoformat(when.strip().replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return when.timestamp()


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(float(epoch), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def geometric_height(geopotential_height):
    return EARTH_RADIUS * geopotential_height / (EARTH_RADIUS - geopotential_height)


@dataclass
class Forecast:
    times: np.ndarray          # epoch seconds, ascending
    levels_hpa: np.ndarray     # descending, so height ascends
    lats: np.ndarray           # ascending, uniform
    lons: np.ndarray           # ascending, uniform, degrees east (may pass 180)
    data: np.ndarray           # float32 [time, lat, lon, level, (z, u, v, T)]
    orog: np.ndarray | None = None  # terrain height [lat, lon], metres
    source: str = ""
    attrs: dict = field(default_factory=dict)

    # ---------------------------------------------------------------- access

    @property
    def grid(self) -> Grid:
        orog = self.orog if self.orog is not None else np.empty((0, 0), np.float32)
        return Grid(
            self.times.astype(np.float64),
            float(self.lats[0]), float(self.lats[1] - self.lats[0]), len(self.lats),
            float(self.lons[0]), float(self.lons[1] - self.lons[0]), len(self.lons),
            np.log(self.levels_hpa.astype(np.float64) * 100.0),
            np.ascontiguousarray(self.data, dtype=np.float32),
            np.ascontiguousarray(orog, dtype=np.float32),
        )

    def describe(self) -> dict:
        return {
            "source": self.source,
            "start": iso(self.times[0]),
            "end": iso(self.times[-1]),
            "time_steps": len(self.times),
            "lat": [float(self.lats[0]), float(self.lats[-1])],
            "lon": [float(self.lons[0]), float(self.lons[-1])],
            "resolution_deg": float(self.lats[1] - self.lats[0]),
            "levels": len(self.levels_hpa),
            "top_km": round(float(self.data[..., -1, Z].min()) / 1000, 1),
            "has_terrain": self.orog is not None,
        }

    def check_covers(self, lat: float, lon: float, start: float, end: float | None = None):
        """Raise ``ForecastError`` in plain words if a launch is not inside this forecast."""
        lon = self.wrap_lon(lon)
        if not (self.lats[0] <= lat <= self.lats[-1] and self.lons[0] <= lon <= self.lons[-1]):
            raise ForecastError(
                f"Launch site {lat:.2f}, {lon:.2f} is outside the forecast area "
                f"(lat {self.lats[0]:.1f} to {self.lats[-1]:.1f}, lon {self.lons[0]:.1f} to {self.lons[-1]:.1f})."
            )
        if not (self.times[0] <= start < self.times[-1]):
            raise ForecastError(
                f"Launch time {iso(start)} is outside the forecast ({iso(self.times[0])} to {iso(self.times[-1])})."
            )
        if end is not None and end > self.times[-1]:
            raise ForecastError(f"The forecast ends at {iso(self.times[-1])}, before {iso(end)}.")

    def wrap_lon(self, lon: float) -> float:
        """The same meridian expressed in this grid's range."""
        return float(self.lons[0] + (lon - self.lons[0]) % 360.0)

    def save(self, path) -> Path:
        """Write in the compact native format."""
        gh = self.data[..., Z].astype(np.float64)
        gh = EARTH_RADIUS * gh / (EARTH_RADIUS + gh)
        back = lambda a: np.moveaxis(a, 3, 1)  # noqa: E731  [t,y,x,k] -> [t,k,y,x]
        return write_forecast(
            path, self.times, self.levels_hpa, self.lats, self.lons,
            back(gh), back(self.data[..., T]), back(self.data[..., U]), back(self.data[..., V]),
            orog=self.orog, attrs={"source": self.source, **self.attrs},
        )

    def crop(self, lat_range, lon_range, time_range) -> "Forecast":
        """A smaller forecast covering the given ranges (epoch seconds for time)."""
        it = _cover(self.times, *map(to_epoch, time_range))
        iy = _cover(self.lats, *lat_range)
        ix = _cover_lon(self.lons, *lon_range)
        return Forecast(
            self.times[it], self.levels_hpa, self.lats[iy], self.lons[ix],
            self.data[it][:, iy][:, :, ix].copy(),
            None if self.orog is None else self.orog[iy][:, ix].copy(),
            self.source, dict(self.attrs),
        )

    # ------------------------------------------------------------- constructors

    @classmethod
    def load(cls, path, lat_range=None, lon_range=None, time_range=None) -> "Forecast":
        """Read a forecast, optionally only the part inside the given ranges."""
        path = Path(path)
        if not path.exists():
            raise ForecastError(f"Forecast file not found: {path}")
        try:
            with NETCDF, _open(path) as nc:
                return _read(nc, path, lat_range, lon_range, time_range)
        except OSError as exc:
            raise ForecastError(f"Could not read {path}: {exc}") from exc

    @classmethod
    def uniform(cls, u=0.0, v=0.0, start="2024-06-21T00:00:00Z", hours=48.0,
                lat=35.0, lon=-106.0, half_width=10.0, orog=None) -> "Forecast":
        """Constant wind in a standard atmosphere. For tests, and for physics studies without weather."""
        from .physics import standard_atmosphere

        t0 = to_epoch(start)
        times = t0 + np.arange(0, hours + 0.01, 3.0) * 3600
        heights = np.linspace(0.0, 40_000.0, 81)
        t_p = np.array([standard_atmosphere(h) for h in heights])
        lats = np.arange(lat - half_width, lat + half_width + 0.1, 1.0)
        lons = np.arange(lon - half_width, lon + half_width + 0.1, 1.0)
        data = np.empty((len(times), len(lats), len(lons), len(heights), 4), np.float32)
        data[..., Z], data[..., U], data[..., V], data[..., T] = heights, u, v, t_p[:, 0]
        terrain = None if orog is None else np.full((len(lats), len(lons)), orog, np.float32)
        return cls(times, t_p[:, 1] / 100, lats, lons, data, terrain, "uniform")


# -------------------------------------------------------------------- reading


def _open(path: Path) -> netCDF4.Dataset:
    """On Windows the NetCDF library cannot open a path with an accent in it, so such a file goes through memory."""
    if sys.platform == "win32" and not str(path.resolve()).isascii():
        return netCDF4.Dataset(path.name, memory=path.read_bytes())
    return netCDF4.Dataset(path)


def _cover(axis, lo, hi):
    """Slice of an ascending axis that spans lo..hi plus one cell each side."""
    a = max(int(np.searchsorted(axis, lo, "right")) - 1, 0)
    b = min(int(np.searchsorted(axis, hi, "left")) + 1, len(axis))
    if b - a < 2:
        raise ForecastError("The requested area or time is outside the forecast file.")
    return slice(a, b)


def _cover_lon(lons, lo, hi):
    """``_cover`` for longitudes in either convention, for example -10..10 or 350..370."""
    if hi - lo >= 360.0:
        return slice(0, len(lons))
    width = (hi - lo) % 360.0
    center = 0.5 * (lons[0] + lons[-1])
    middle = center + (lo + 0.5 * width - center + 180.0) % 360.0 - 180.0  # the turn nearest the grid
    return _cover(lons, middle - 0.5 * width, middle + 0.5 * width)


def _find(nc, key, required=True):
    for name in _NAMES[key]:
        if name in nc.variables:
            return nc.variables[name]
    if required:
        raise ForecastError(f"The forecast file has no '{key}' variable (looked for {', '.join(_NAMES[key])}).")
    return None


def _read(nc, path, lat_range, lon_range, time_range) -> Forecast:
    tv = _find(nc, "time")
    # Older EarthSHAB GFS files carry no units; they count days from year 1.
    units = getattr(tv, "units", "days since 0001-01-01")
    dates = netCDF4.num2date(tv[:], units, getattr(tv, "calendar", "standard"))
    times = np.array([
        datetime(d.year, d.month, d.day, d.hour, d.minute, d.second, tzinfo=timezone.utc).timestamp()
        for d in np.atleast_1d(dates)
    ])
    # "days since" stored as floats can land a fraction of a second off the hour.
    times = np.round(times / 60) * 60
    levels = np.asarray(_find(nc, "level")[:], float)
    lats = np.asarray(_find(nc, "lat")[:], float)
    lons = np.asarray(_find(nc, "lon")[:], float)
    u = _find(nc, "u")
    if u.ndim != 4:
        raise ForecastError(f"{path.name}: wind should be [time, level, latitude, longitude], not [{', '.join(u.dimensions)}].")
    for axis in (lats, lons):
        if len(axis) < 2 or not np.allclose(np.diff(axis), axis[1] - axis[0], rtol=0.01):
            raise ForecastError(f"{path.name} is not on a regular latitude-longitude grid.")
    height = _find(nc, "height", required=False)
    geopotential = None if height is not None else _find(nc, "geopotential")
    temperature = _find(nc, "t", required=False)

    order_y = slice(None) if lats[0] < lats[-1] else slice(None, None, -1)
    lats = lats[order_y]

    # Older files store the whole globe with everything outside a box masked out.
    for k in sorted(range(len(levels)), key=lambda k: abs(k - len(levels) // 2)):
        probe = np.ma.getmaskarray(u[:, k])
        if not probe.all():  # this level was not skipped
            break
    keep_t, keep_y, keep_x = (~probe.all(axis=ax) for ax in ((1, 2), (0, 2), (0, 1)))
    if not keep_t.any():
        raise ForecastError(f"{path.name} contains no wind data.")
    st, sy, sx = (slice(k.argmax(), len(k) - k[::-1].argmax()) for k in (keep_t, keep_y[order_y], keep_x))

    times, lats, lons = times[st], lats[sy], lons[sx]
    if time_range is not None:
        s = _cover(times, *map(to_epoch, time_range))
        times, st = times[s], slice(st.start + s.start, st.start + s.stop)
    if lat_range is not None:
        s = _cover(lats, *lat_range)
        lats, sy = lats[s], slice(sy.start + s.start, sy.start + s.stop)
    if lon_range is not None:
        s = _cover_lon(lons, *lon_range)
        lons, sx = lons[s], slice(sx.start + s.start, sx.start + s.stop)
    if lons[0] >= 180:
        lons = lons - 360.0

    if order_y.step == -1:  # translate ascending-latitude slice back to file order
        n = len(keep_y)
        file_y, flip = slice(n - sy.stop, n - sy.start), slice(None, None, -1)
    else:
        file_y, flip = sy, slice(None)

    # Levels ordered from the ground up; drop those above ~50 km (no balloon gets there).
    order_k = np.argsort(-levels)
    order_k = order_k[levels[order_k] >= 0.9]

    def field4(var):
        a = np.ma.filled(var[st, :, file_y, sx].astype(np.float32), np.nan)
        return np.moveaxis(a[:, order_k][:, :, flip], 1, 3)

    z = field4(height) if height is not None else field4(geopotential) / G0
    known = np.flatnonzero(~np.isnan(z).all(axis=(0, 1, 2)))  # beyond these there is no height to go by
    if not len(known):
        raise ForecastError(f"{path.name} contains no heights.")
    order_k, z = order_k[known[0]:known[-1] + 1], z[..., known[0]:known[-1] + 1]
    uu, vv = field4(u), field4(_find(nc, "v"))
    lnp = np.log(levels[order_k] * 100.0)
    z = _fill_levels(z, lnp)
    if temperature is not None:
        tt = _fill_levels(field4(temperature), lnp)
    else:
        tt = _temperature_from_thickness(z, lnp)
    data = np.stack([geometric_height(z), _fill_levels(uu, lnp), _fill_levels(vv, lnp), tt], axis=-1)

    orog = _find(nc, "orog", required=False)
    if orog is not None:
        orog = np.ma.filled(orog[file_y, sx].astype(np.float32), 0.0)[flip]
    source = str(getattr(nc, "source", "")) or path.name
    return Forecast(times, levels[order_k], lats, lons, data.astype(np.float32), orog, source,
                    {k: str(getattr(nc, k)) for k in ("cycle", "created") if hasattr(nc, k)})


def _fill_levels(a, lnp):
    """Interpolate missing pressure levels in each column (old files skip a few for some fields)."""
    bad = np.isnan(a)
    if not bad.any():
        return a
    missing = bad.all(axis=(0, 1, 2))
    if (bad.any(axis=(0, 1, 2)) != missing).any():
        columns = a.reshape(-1, a.shape[-1])
        for row in np.flatnonzero(np.isnan(columns).any(axis=1)):
            ok = ~np.isnan(columns[row])
            if not ok.any():
                raise ForecastError("The forecast has grid columns with no data.")
            columns[row] = np.interp(-lnp, -lnp[ok], columns[row][ok])
        return columns.reshape(a.shape)
    good = np.flatnonzero(~missing)
    for k in np.flatnonzero(missing):
        j = np.searchsorted(good, k)
        if j == 0 or j == len(good):
            a[..., k] = a[..., good[min(j, len(good) - 1)]]
        else:
            lo, hi = good[j - 1], good[j]
            w = (lnp[k] - lnp[lo]) / (lnp[hi] - lnp[lo])
            a[..., k] = (1 - w) * a[..., lo] + w * a[..., hi]
    return a


def _temperature_from_thickness(z, lnp):
    """Layer-mean temperature implied by the spacing of pressure levels (hydrostatic balance)."""
    layer = G0 * np.diff(z, axis=-1) / (R_AIR * -np.diff(lnp))
    t = np.empty_like(z)
    t[..., 1:-1] = 0.5 * (layer[..., 1:] + layer[..., :-1])
    t[..., 0], t[..., -1] = layer[..., 0], layer[..., -1]
    return t


# -------------------------------------------------------------------- writing


def _write(nc, times, levels_hpa, lats, lons, gh, t, u, v, orog, attrs):
    nc.Conventions = "CF-1.8"
    nc.created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for key, value in attrs.items():
        if key != "created":
            nc.setncattr(key, str(value))
    axes = (
        ("time", times, "f8", "seconds since 1970-01-01 00:00:00"),
        ("level", levels_hpa, "f4", "hPa"),
        ("latitude", lats, "f8", "degrees_north"),
        ("longitude", lons, "f8", "degrees_east"),
    )
    for name, values, kind, units in axes:
        nc.createDimension(name, len(values))
        var = nc.createVariable(name, kind, (name,))
        var.units = units
        var[:] = values
    dims = ("time", "level", "latitude", "longitude")
    for name, values, units in (("t", t, "K"), ("u", u, "m s-1"), ("v", v, "m s-1")):
        values = np.asarray(values)
        lo, hi = float(np.nanmin(values)), float(np.nanmax(values))
        var = nc.createVariable(name, "i2", dims, zlib=True, complevel=4, shuffle=True, fill_value=-32768)
        var.units = units
        var.scale_factor = max((hi - lo) / 65000.0, 1e-6)
        var.add_offset = 0.5 * (hi + lo)
        var[:] = np.ma.masked_invalid(values)
    var = nc.createVariable("gh", "f4", dims, zlib=True, complevel=4, shuffle=True)
    var.units = "gpm"
    var[:] = np.round(np.asarray(gh), 1)
    if orog is not None:
        var = nc.createVariable("orog", "f4", ("latitude", "longitude"), zlib=True)
        var.units = "m"
        var[:] = orog


def write_forecast(path, times, levels_hpa, lats, lons, gh, t, u, v, orog=None, attrs=None) -> Path:
    """Write a forecast in the native format.

    ``times`` are epoch seconds; ``gh`` (geopotential metres), ``t`` (K), ``u`` and ``v``
    (m/s) are ``[time, level, lat, lon]``; ``orog`` is ``[lat, lon]`` in metres. Fields are
    packed to 16 bits and compressed, which keeps wind to about 0.005 m/s.
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".part")
    with NETCDF:
        nc = netCDF4.Dataset(path.name, "w", memory=1024)  # in memory for the reason in _open; it grows as needed
        try:
            _write(nc, times, levels_hpa, lats, lons, gh, t, u, v, orog, attrs or {})
        finally:
            content = nc.close()
    partial.write_bytes(content)
    partial.replace(path)
    return path
