"""Reading, cropping and writing forecasts, in every file layout that is accepted."""

from concurrent.futures import ThreadPoolExecutor

import netCDF4
import numpy as np
import pytest

from shab.engine import weather
from shab.forecast import Forecast, ForecastError, geometric_height, iso, to_epoch, write_forecast

START = to_epoch("2024-06-21T00:00Z")
LEVELS = np.array([1000.0, 850, 500, 250, 100, 10])
LATS, LONS = np.arange(30.0, 37), np.arange(-110.0, -101)


def fields(times=(0, 3, 6), levels=LEVELS, lats=LATS, lons=LONS):
    """Heights and winds that differ at every place, time and level: (gh, t, u, v) as [time, level, lat, lon]."""
    h, k, y, x = np.meshgrid(times, 16_000 * np.log10(1013 / np.asarray(levels)), lats, lons, indexing="ij")
    return k + 5 * h + y, 288 - k / 400, k / 1000 + 0.1 * x, y - h


def write(path, names, times=(0, 3, 6), levels=LEVELS, lats=LATS, lons=LONS, units="hours since 2024-06-21", scale=1.0,
          time_values=None, missing=(), box=None):
    """A forecast file with the given variable names, in the order time, level, lat, lon, gh, t, u, v.

    ``missing`` lists (variable, level index) to mask out; ``box`` masks all but these (lat, lon) slices.
    """
    dims = names[:4]
    with netCDF4.Dataset(path, "w") as nc:
        for name, values in zip(dims, (times if time_values is None else time_values, levels, lats, lons)):
            nc.createDimension(name, len(values))
            nc.createVariable(name, "f8", (name,))[:] = values
        if units:
            nc[dims[0]].units = units
        for name, values in zip(names[4:], fields(times, levels, lats, lons)):
            values = np.ma.masked_array(values, False)
            if name == names[4]:
                values *= scale
            for variable, k in missing:
                if variable == name:
                    values[:, k] = np.ma.masked
            if box:
                outside = np.ones(values.shape, bool)
                outside[:, :, box[0], box[1]] = False
                values[outside] = np.ma.masked
            nc.createVariable(name, "f4", dims, fill_value=9.999e20)[:] = values
    return path


GFS = ("time", "lev", "lat", "lon", "hgtprs", "tmpprs", "ugrdprs", "vgrdprs")
ERA5_OLD = ("time", "level", "latitude", "longitude", "z", "t", "u", "v")
ERA5_NEW = ("valid_time", "pressure_level", "latitude", "longitude", "z", "t", "u", "v")


def assert_truth(forecast, hour=3, lat=33.0, lon=-105.0, level=500.0, u=None, v=None, t=None):
    """The forecast holds the right numbers at one grid point, looked up the way the simulator does it."""
    k = 16_000 * np.log10(1013 / level)
    height = geometric_height(k + 5 * hour + lat)
    got = weather(forecast.grid, START + hour * 3600, lat, forecast.wrap_lon(lon), height, 0, 0)
    truth = (k / 1000 + 0.1 * lon if u is None else u, lat - hour if v is None else v, 288 - k / 400 if t is None else t)
    assert got[:3] == pytest.approx(truth, abs=0.02)
    assert got[3] == pytest.approx(level * 100, rel=1e-4)


# ----------------------------------------------------------------- file layouts


def test_old_earthshab_gfs_layout(tmp_path):
    """Days since year 1 without units, and a whole globe that is masked outside a box."""
    lats, lons = np.arange(-90.0, 91, 3), np.arange(0.0, 360, 3)
    days = 739_059 + np.array([0, 3, 6]) / 24  # a real file has 738390.5 for 2022-08-22 12:00, 668.5 days earlier
    path = write(tmp_path / "gfs.nc", GFS, lats=lats, lons=lons, units=None, time_values=days, box=(slice(38, 46), slice(80, 90)))
    forecast = Forecast.load(path)
    assert iso(forecast.times[0]) == "2024-06-21T00:00:00Z" and len(forecast.times) == 3
    assert forecast.describe()["lat"] == [24, 45] and forecast.describe()["lon"] == [-120, -93]
    # The made-up wind was written for longitude 255; the forecast calls that place -105.
    assert_truth(forecast, u=16 * np.log10(1013 / 500) + 25.5)


@pytest.mark.parametrize("names", [ERA5_OLD, ERA5_NEW])
@pytest.mark.parametrize("units, zero", [("hours since 1900-01-01 00:00:00.0", "1900-01-01"), ("seconds since 1970-01-01", None)])
def test_era5_layout(tmp_path, names, units, zero):
    """Geopotential instead of height, north first, highest level first, other clocks."""
    hours = START / 3600 - to_epoch(zero) / 3600 + np.arange(3) * 3 if zero else START + np.arange(3) * 10_800
    path = write(tmp_path / "era5.nc", names, levels=LEVELS[::-1], lats=LATS[::-1], units=units, scale=9.80665, time_values=hours)
    forecast = Forecast.load(path)
    assert (np.diff(forecast.lats) > 0).all() and (np.diff(forecast.levels_hpa) < 0).all()
    assert forecast.times.tolist() == [START, START + 10_800, START + 21_600]
    for level in (850.0, 250.0):
        assert_truth(forecast, level=level)
    assert_truth(forecast, lat=36.0, lon=-102.0, hour=6)


def test_eastern_longitudes_become_western(tmp_path):
    path = write(tmp_path / "east.nc", GFS, lons=np.arange(250.0, 259))
    assert Forecast.load(path).describe()["lon"] == [-110, -102]


@pytest.mark.parametrize("variable, k", [("ugrdprs", 3), ("ugrdprs", 2), ("tmpprs", 1), ("hgtprs", 2)])
def test_a_missing_level_is_interpolated(tmp_path, variable, k):
    """Old GFS files skip some levels for some fields. Level 3 is the one also used to find the masked box."""
    full, holes = (Forecast.load(write(tmp_path / f"{i}.nc", GFS, missing=m)) for i, m in enumerate(((), [(variable, k)])))
    assert holes.data.shape == full.data.shape and np.isfinite(holes.data).all()
    # Every field here is linear in log pressure, so filling the gap restores it.
    np.testing.assert_allclose(holes.data[..., 1:], full.data[..., 1:], atol=0.02)
    np.testing.assert_allclose(holes.data[..., 0], full.data[..., 0], atol=30)


def test_levels_without_height_at_the_top_are_dropped(tmp_path):
    forecast = Forecast.load(write(tmp_path / "a.nc", GFS, missing=[("hgtprs", 5)]))
    assert forecast.levels_hpa.tolist() == LEVELS[:5].tolist()
    assert np.isfinite(weather(forecast.grid, START, 33.0, -105.0, 30_000.0, 0, 0)[:4]).all()


def test_temperature_from_heights_when_the_file_has_none(tmp_path):
    path = write(tmp_path / "a.nc", GFS)
    with netCDF4.Dataset(path, "a") as nc:
        nc.renameVariable("tmpprs", "something_else")
    # Heights of 16000 log10(p0/p) are those of an atmosphere at one temperature: g H / R with H = 16000 / ln 10.
    assert Forecast.load(path).data[..., 3] == pytest.approx(9.80665 * 16_000 / np.log(10) / 287.058, abs=0.2)


# ----------------------------------------------------------- selecting and storing


def test_save_and_load_round_trip(tmp_path, example_forecast):
    again = Forecast.load(example_forecast.save(tmp_path / "copy.nc"))
    np.testing.assert_allclose(again.data[..., 0], example_forecast.data[..., 0], atol=0.2)
    np.testing.assert_allclose(again.data[..., 1:], example_forecast.data[..., 1:], atol=0.01)
    np.testing.assert_allclose(again.orog, example_forecast.orog)
    for name in ("times", "lats", "lons", "levels_hpa"):
        np.testing.assert_allclose(getattr(again, name), getattr(example_forecast, name))
    assert again.source == example_forecast.source and again.attrs["cycle"] == example_forecast.attrs["cycle"]
    assert not list(tmp_path.glob("*.part"))


@pytest.mark.filterwarnings("ignore:invalid value")
def test_the_folder_may_have_an_accent_in_its_name(tmp_path, calm):
    path = calm.save(tmp_path / "Zoë" / "prévision.nc")
    assert np.allclose(Forecast.load(path).data, calm.data, atol=0.05)
    assert [p.name for p in path.parent.iterdir()] == ["prévision.nc"]


def test_write_keeps_gaps_as_gaps(tmp_path):
    gh, t, u, v = fields()
    u[:, 2] = np.nan
    path = write_forecast(tmp_path / "gap.nc", START + np.arange(3) * 10_800, LEVELS, LATS, LONS, gh, t, u, v)
    assert_truth(Forecast.load(path))


@pytest.mark.parametrize("lons", [(-107.5, -104.5), (252.5, 255.5)])
def test_loading_a_part_equals_cropping_the_whole(tmp_path, lons):
    path = write(tmp_path / "a.nc", ERA5_OLD, lats=LATS[::-1], scale=9.80665)
    want = dict(lat_range=(31.5, 33.5), lon_range=lons, time_range=("2024-06-21T01:00Z", "2024-06-21T02:00Z"))
    part, crop = Forecast.load(path, **want), Forecast.load(path).crop(**want)
    for f in (part, crop):
        assert f.lats.tolist() == [31, 32, 33, 34] and f.lons.tolist() == [-108, -107, -106, -105, -104]
        assert f.times.tolist() == [START, START + 10_800]
        assert_truth(f, hour=0, lat=32.0)
    np.testing.assert_array_equal(part.data, crop.data)


def test_a_crop_may_reach_past_any_edge(calm):
    t = (calm.times[0], calm.times[2])
    whole = [calm.lons[0], calm.lons[-1]]
    assert calm.crop((20, 60), (-130, -90), t).describe()["lon"] == whole
    assert calm.crop((20, 60), (-180, 180), t).describe()["lon"] == whole
    assert calm.crop((20, 30), (-130, -110.5), t).describe()["lon"] == [whole[0], -110]
    assert calm.crop((40, 60), (249.5, 300), t).describe()["lon"] == [-111, whole[1]]
    for lat, lon in (((20, 30), (0, 20)), ((-30, -20), (-110, -105))):
        with pytest.raises(ForecastError, match="outside"):
            calm.crop(lat, lon, t)


def test_crop_across_the_date_line():
    forecast = Forecast.uniform(lon=180.0, half_width=5)
    assert forecast.lons[[0, -1]].tolist() == [175, 185]
    part = forecast.crop((34, 36), (178, -178), forecast.times[[0, 1]])
    assert part.lons[[0, -1]].tolist() == [178, 182]
    assert part.wrap_lon(-179) == part.wrap_lon(181) == 181
    part.check_covers(35, -179, part.times[0])


# ------------------------------------------------------------------------ errors


def test_launch_outside_the_forecast_is_explained(calm):
    calm.check_covers(35, 254, calm.times[0])
    for where, words in (((60, -106, calm.times[0]), "area"), ((35, 10, calm.times[0]), "area"),
                         ((35, -106, calm.times[-1]), "2024-06-22T12:00:00Z"), ((35, -106, calm.times[0] - 1), "outside the forecast")):
        with pytest.raises(ForecastError, match=words):
            calm.check_covers(*where)
    with pytest.raises(ForecastError, match="ends at"):
        calm.check_covers(35, -106, calm.times[0], calm.times[-1] + 1)


def test_unusable_files_are_explained(tmp_path):
    junk = tmp_path / "junk.nc"
    junk.write_text("not a forecast")
    with pytest.raises(ForecastError, match="Could not read"):
        Forecast.load(junk)
    with pytest.raises(ForecastError, match="not found"):
        Forecast.load(tmp_path / "nothing.nc")
    with pytest.raises(ForecastError, match="no 'v' variable"):
        Forecast.load(write(tmp_path / "v.nc", (*GFS[:7], "gust")))
    with pytest.raises(ForecastError, match="no wind data"):
        Forecast.load(write(tmp_path / "w.nc", GFS, missing=[("ugrdprs", k) for k in range(6)]))
    with pytest.raises(ForecastError, match="regular"):
        Forecast.load(write(tmp_path / "g.nc", GFS, lats=np.array([30.0, 31, 33, 36])))


def test_times_are_utc_unless_they_say_otherwise():
    assert to_epoch("2024-06-21T00:00Z") == to_epoch("2024-06-21 00:00") == to_epoch("2024-06-20T18:00-06:00") == 1_718_928_000
    assert iso(1_718_928_000) == "2024-06-21T00:00:00Z"


def test_the_example_forecast_is_sound(example_forecast):
    d = example_forecast.data
    assert (np.diff(d[..., 0], axis=3) > 0).all()  # height rises from level to level
    assert 180 < d[..., 3].min() and d[..., 3].max() < 330 and abs(d[..., 1:3]).max() < 100
    # Temperature and spacing of the levels come from separate fields and must agree: hydrostatic balance.
    warmth = 0.5 * (d[..., 1:, 3] + d[..., :-1, 3])
    spacing = 287.058 / 9.80665 * warmth * -np.diff(np.log(example_forecast.levels_hpa))
    assert np.median(np.diff(d[..., 0], axis=3) / spacing) == pytest.approx(1.0, abs=0.01)


def test_files_can_be_read_and_written_from_several_threads(tmp_path):
    fc = Forecast.uniform(hours=6, half_width=3)
    paths = [fc.save(tmp_path / f"{i}.nc") for i in range(4)]
    with ThreadPoolExecutor(4) as pool:
        reads = [pool.submit(Forecast.load, p) for p in paths * 3]
        writes = [pool.submit(fc.save, tmp_path / f"more{i}.nc") for i in range(4)]
        assert all(len(r.result().times) == 3 for r in reads) and all(w.result().exists() for w in writes)
