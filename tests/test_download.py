"""Downloader tests. A fake NOAA serves real GRIB2 bytes from memory, so no network is needed.

Set SHAB_LIVE_TESTS=1 to also fetch a small real forecast from the AWS archive.
"""

import os
import re
import threading
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import eccodes
import numpy as np
import pytest
import requests

from shab import download
from shab.download import Box, download_gfs, latest_cycle
from shab.forecast import Forecast, ForecastError, geometric_height, to_epoch

LEVELS = (1000, 500, 5)
TERRAIN = 1500.0
CYCLE = datetime(2024, 6, 20, 12, tzinfo=timezone.utc)
OLDER = CYCLE - timedelta(hours=6)
LAUNCH = datetime(2024, 6, 20, 14, 30, tzinfo=timezone.utc)


def truth(name, level, hour, lat, lon):
    """A made-up atmosphere that differs at every place, time, level and variable."""
    base = {"HGT": 16000 * np.log10(1013 / level), "TMP": 250.0, "UGRD": 10.0, "VGRD": -10.0}[name]
    return base + 0.5 * hour + 0.01 * level + 0.1 * np.asarray(lat) + 5 * np.sin(np.radians(lon))


def grib(name, level, cycle, hour, lats, lons, north_first=True):
    """One GRIB2 message on a regular grid; level "surface" holds the terrain."""
    category, number = {v: k for k, v in download._PARAMETERS.items()}[name]
    ground = level == "surface"
    rows = lats[::-1] if north_first else lats
    values = np.full((len(lats), len(lons)), TERRAIN) if ground else truth(name, level, hour, rows[:, None], lons)
    gid = eccodes.codes_grib_new_from_samples("regular_ll_pl_grib2")
    for key, value in {
        "dataDate": int(f"{cycle:%Y%m%d}"), "dataTime": cycle.hour * 100, "forecastTime": hour,
        "parameterCategory": category, "parameterNumber": number,
        "typeOfLevel": "surface" if ground else "isobaricInhPa", "level": 0 if ground else level,
        "Ni": len(lons), "Nj": len(lats), "jScansPositively": int(not north_first),
        "latitudeOfFirstGridPointInDegrees": rows[0], "latitudeOfLastGridPointInDegrees": rows[-1],
        "longitudeOfFirstGridPointInDegrees": lons[0] % 360, "longitudeOfLastGridPointInDegrees": lons[-1] % 360,
        "iDirectionIncrementInDegrees": 0.25, "jDirectionIncrementInDegrees": 0.25, "bitsPerValue": 24,
    }.items():
        eccodes.codes_set(gid, key, value)
    eccodes.codes_set_values(gid, values.ravel())
    message = eccodes.codes_get_message(gid)
    eccodes.codes_release(gid)
    return message


class Reply:
    def __init__(self, status_code=200, content=b""):
        self.status_code, self.content = status_code, content


class FakeNOAA:
    """Stands in for a ``requests`` session talking to both servers."""

    def __init__(self, *published, last_hour=384):
        self.published = {f"{c:%Y%m%d/%H}": c for c in published}
        self.last_hour = last_hour
        self.calls = []        # (time, url)
        self.faults = []       # [url pattern, replies or exceptions to give first]
        self.left_out = set()  # (name, level, hour)
        self.north_first = True
        self._files, self._lock = {}, threading.Lock()

    def get(self, url, headers, timeout, allow_redirects):
        assert headers["User-Agent"] == "shab-forecast-client/3" and not allow_redirects
        with self._lock:
            self.calls.append((time.monotonic(), url))
            for pattern, replies in self.faults:
                if replies and re.search(pattern, url):
                    fault = replies.pop(0)
                    if isinstance(fault, Exception):
                        raise fault
                    return fault
        query = {k: v[0] for k, v in parse_qs(urlsplit(url).query, keep_blank_values=True).items()}
        path = f"{query['dir']}/{query['file']}" if query else urlsplit(url).path
        run, hour, idx = re.search(r"gfs\.(\d{8}/\d\d)/atmos/gfs\.t\d\dz\.pgrb2\.0p25\.f(\d{3})(\.idx)?$", path).groups()
        if run not in self.published or int(hour) > self.last_hour:
            return Reply(404)
        if query:
            return Reply(200, self._filtered(query, self.published[run], int(hour)))
        body, index = self._whole_globe(self.published[run], int(hour))
        if idx:
            return Reply(200, index)
        first, last = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
        return Reply(206, body[first:last + 1])

    def urls(self, pattern):
        return [url for _, url in self.calls if re.search(pattern, url)]

    def _filtered(self, query, run, hour):
        """What NOAA's GRIB filter does: only the ticked variables and levels, only the box."""
        lats = np.arange(float(query["bottomlat"]), float(query["toplat"]) + 0.1, 0.25)
        lons = np.arange(float(query["leftlon"]), float(query["rightlon"]) + 0.1, 0.25)[:1440]
        levels = [k for k in LEVELS if f"lev_{k}_mb" in query] + ["surface"] * ("lev_surface" in query)
        names = [n for n in ("HGT", "TMP", "UGRD", "VGRD") if f"var_{n}" in query]
        return b"".join(grib(n, k, run, hour, lats, lons, self.north_first) for k in levels for n in names
                        if (n, k, hour) not in self.left_out)

    def _whole_globe(self, run, hour):
        with self._lock:
            if (run, hour) not in self._files:
                lats, lons = np.arange(-90, 90.1, 0.25), np.arange(0, 360, 0.25)
                body, index = b"", ""
                listed = [(n, k) for k in LEVELS for n in ("HGT", "TMP", "RH", "UGRD", "VGRD")]
                for name, level in [*listed, ("HGT", "surface"), ("RH", 2)]:
                    if (name, level, hour) not in self.left_out:
                        place = level if level == "surface" else f"{level} mb"
                        index += f"{len(index)}:{len(body)}:d={run:%Y%m%d%H}:{name}:{place}:{hour} hour fcst:\n"
                        body += b"junk" * 99 if name == "RH" else grib(name, level, run, hour, lats, lons)
                self._files[run, hour] = body, index.encode()
            return self._files[run, hour]


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    """The clock stands at launch time, there are three levels, and nothing waits."""
    monkeypatch.setattr(download, "_now", LAUNCH.timestamp)
    monkeypatch.setattr(download, "LEVELS_HPA", LEVELS)
    monkeypatch.setattr(download, "BACKOFF_SECONDS", 0.0)
    monkeypatch.setitem(download._SOURCES, "nomads", replace(download._SOURCES["nomads"], interval=0.0))


def assert_true_to_source(path, hours, run=CYCLE):
    f = Forecast.load(path)
    assert list((f.times - run.timestamp()) / 3600) == hours
    assert list(f.levels_hpa) == list(LEVELS)
    for i, hour in enumerate(hours):
        for k, level in enumerate(LEVELS):
            expected = [truth(n, level, hour, f.lats[:, None], f.lons) for n in ("HGT", "UGRD", "VGRD", "TMP")]
            expected[0] = geometric_height(expected[0])
            np.testing.assert_allclose(np.moveaxis(f.data[i, :, :, k], -1, 0), expected, atol=0.1)
    np.testing.assert_allclose(f.orog, TERRAIN, atol=0.1)
    return f


# ---------------------------------------------------------------- both sources


@pytest.mark.parametrize("source", ["nomads", "aws"])
def test_download_holds_the_right_values_and_only_the_needed_hours(source, tmp_path):
    noaa, seen = FakeNOAA(CYCLE), []
    path = download_gfs(34.6, -106.8, LAUNCH, 2, half_width=1, source=source, out=tmp_path, session=noaa,
                        progress=lambda *update: seen.append(update))
    assert path == tmp_path / "gfs_20240620_12_f002-005_34.60N_106.80W.nc"
    f = assert_true_to_source(path, [2, 3, 4, 5])
    assert (f.lats[0], f.lats[-1], f.lons[0], f.lons[-1]) == (33.5, 35.75, -108.0, -105.75)
    assert f.attrs["cycle"] == "2024-06-20T12:00:00Z"
    done, total, message = seen[-1]
    assert done == total and "2024-06-20 12Z" in message


@pytest.mark.parametrize("source", ["nomads", "aws"])
@pytest.mark.parametrize("lat, lon, lats, lons", [
    (51.5, 0.1, (50.5, 52.5), (-1.0, 1.25)),          # across Greenwich
    (-17.0, 179.5, (-18.0, -16.0), (178.5, 180.5)),   # across the dateline, from either side
    (-17.0, -179.5, (-18.0, -16.0), (179.5, 181.5)),
    (89.5, 20.0, (88.5, 90.0), (19.0, 21.0)),         # clamped at the pole
])
def test_awkward_places(source, lat, lon, lats, lons, tmp_path):
    path = download_gfs(lat, lon, CYCLE, 1, half_width=1, source=source, out=tmp_path / "f.nc", session=FakeNOAA(CYCLE))
    f = assert_true_to_source(path, [0, 1])
    assert (f.lats[0], f.lats[-1], f.lons[0], f.lons[-1]) == (*lats, *lons)
    f.check_covers(lat, lon, CYCLE.timestamp())


def test_whole_globe_and_uneven_box(tmp_path):
    path = download_gfs(0, 0, CYCLE, 1, half_width=(2, 180), source="nomads", out=tmp_path, session=FakeNOAA(CYCLE))
    f = assert_true_to_source(path, [0, 1])
    assert (len(f.lats), f.lons[0], f.lons[-1]) == (17, -180, 180)


@pytest.mark.parametrize("source", ["nomads", "aws"])
def test_missing_data_is_an_error_and_leaves_no_file(source, tmp_path):
    noaa = FakeNOAA(CYCLE)
    noaa.left_out = {("VGRD", 500, 3)}
    with pytest.raises(ForecastError, match="missing for forecast hours f003"):
        download_gfs(34, -106, LAUNCH, 2, half_width=1, source=source, out=tmp_path, session=noaa)
    assert not list(tmp_path.iterdir())


def test_a_level_gfs_never_provides_is_left_out(tmp_path):
    noaa = FakeNOAA(CYCLE)
    noaa.left_out = {(n, 5, h) for n in ("HGT", "TMP", "UGRD", "VGRD") for h in range(9)}
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, source="nomads", out=tmp_path, session=noaa)
    assert list(Forecast.load(path).levels_hpa) == [1000, 500]


# ------------------------------------------------------------------ choosing


def test_newest_published_cycle_that_spans_the_window_is_used(tmp_path):
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, source="aws", out=tmp_path, session=FakeNOAA(OLDER))
    assert_true_to_source(path, [8, 9, 10, 11], run=OLDER)


def test_half_published_cycle_falls_back_to_the_one_before(tmp_path):
    noaa = FakeNOAA(CYCLE, OLDER)
    noaa.faults = [["filter.*t12z.*f004", [Reply(404)]]]
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, source="nomads", out=tmp_path, session=noaa)
    assert_true_to_source(path, [8, 9, 10, 11], run=OLDER)


def test_plan_uses_the_fewest_steps():
    begin = LAUNCH.timestamp()
    assert download._plan(begin, 14, 1, CYCLE)[0][1] == list(range(2, 18))
    assert download._plan(begin, 14, 3, CYCLE)[0][1] == [0, 3, 6, 9, 12, 15, 18]
    assert download._plan(CYCLE.timestamp(), 6, 3, CYCLE)[0][1] == [0, 3, 6]
    # hourly output ends at f120
    assert download._plan(CYCLE.timestamp() + 118.5 * 3600, 8, 1, CYCLE)[0][1] == [118, 119, 120, 123, 126, 129]


@pytest.mark.parametrize("change, words", [
    ({"cycle": "2024-06-20T18:00Z"}, "before the chosen cycle"),
    ({"cycle": "2024-06-20T13:00Z"}, "00, 06, 12 and 18"),
    ({"hours": 400}, "16 days"),
    ({"hours": 0}, "more than 0"),
    ({"step_hours": 5}, "steps of 1, 3, 6"),
    ({"lat": 95}, "usable area"),
    ({"source": "ftp"}, "Unknown forecast source"),
    ({"cycle": "2024-06-20T06:00Z"}, "does not have the 2024-06-20 06Z cycle"),
])
def test_impossible_requests_are_explained(change, words, tmp_path):
    request = {"lat": 34, "lon": -106, "start": LAUNCH, "hours": 2, "source": "aws", "session": FakeNOAA(CYCLE)}
    with pytest.raises(ForecastError, match=words):
        download_gfs(**{**request, "out": tmp_path, **change})


def test_latest_cycle_needs_the_whole_window():
    assert latest_cycle(LAUNCH, "aws", session=FakeNOAA(CYCLE, OLDER)) == CYCLE
    assert latest_cycle(session=FakeNOAA(OLDER)) == OLDER
    still_uploading = FakeNOAA(CYCLE, OLDER, last_hour=27)
    assert latest_cycle(LAUNCH, hours=24, session=still_uploading) == CYCLE  # needs f027
    assert latest_cycle(LAUNCH, hours=18, session=FakeNOAA(OLDER, last_hour=27)) == OLDER
    with pytest.raises(ForecastError, match="does not have"):
        latest_cycle(LAUNCH, hours=48, session=still_uploading)


def test_auto_goes_straight_to_the_archive_for_old_launches(tmp_path):
    past = CYCLE - timedelta(days=30)
    noaa = FakeNOAA(past)
    download_gfs(34, -106, past, 1, half_width=1, out=tmp_path, session=noaa)
    assert not noaa.urls("nomads")


# ------------------------------------------------------------ troubled networks

BLOCKED = Reply(302)
WEB_PAGE = Reply(200, b"<html><h1>Error</h1>something broke</html>")
NOT_THERE = Reply(200, b"<html><p>data file is not present: /com/gfs/prod/x</p></html>")


@pytest.mark.parametrize("source, pattern", [("nomads", "filter.*f003"), ("aws", "f003$")])
def test_passing_trouble_is_retried(source, pattern, tmp_path):
    noaa = FakeNOAA(CYCLE)
    cut_short = Reply(200, grib("HGT", 500, CYCLE, 3, np.arange(30, 32.0, 0.25), np.arange(10, 12.0, 0.25))[:-9])
    noaa.faults = [[pattern, [requests.ConnectionError("gone"), Reply(503), cut_short, WEB_PAGE]]]
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, source=source, out=tmp_path, session=noaa)
    assert_true_to_source(path, [2, 3, 4, 5])


@pytest.mark.parametrize("reply", [BLOCKED, Reply(403)])
def test_when_nomads_blocks_us_we_stop_asking_and_use_the_archive(reply, tmp_path):
    noaa, seen = FakeNOAA(CYCLE), []
    noaa.faults = [["nomads", [reply] * 99]]
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, out=tmp_path, session=noaa,
                        progress=lambda done, total, message: seen.append(message))
    assert_true_to_source(path, [2, 3, 4, 5])
    assert len(noaa.urls("nomads")) == 1
    assert any("Switching to the AWS archive" in message for message in seen)
    assert "AWS" in Forecast.load(path).source


def test_error_page_for_an_absent_file_means_not_published(tmp_path):
    noaa = FakeNOAA(CYCLE)
    noaa.faults = [["filter", [NOT_THERE] * 99]]
    with pytest.raises(ForecastError, match="does not have the 2024-06-20 12Z cycle"):
        download_gfs(34, -106, LAUNCH, 2, half_width=1, cycle=CYCLE, source="nomads", out=tmp_path, session=noaa)


def test_no_internet_is_said_plainly_for_both_sources(tmp_path):
    noaa = FakeNOAA(CYCLE)
    noaa.faults = [["", [requests.ConnectionError("no route")] * 999]]
    with pytest.raises(ForecastError, match="NOMADS: the connection failed.*AWS archive: .*Check the internet"):
        download_gfs(34, -106, LAUNCH, 2, half_width=1, out=tmp_path, session=noaa)


# ------------------------------------------------------------------- requests


def test_nomads_request():
    url = urlsplit(download._nomads_url(CYCLE, 6, Box.around(34.6, -106.8, 3), terrain=True))
    query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
    assert url.path == "/cgi-bin/filter_gfs_0p25.pl"
    assert query["file"] == "gfs.t12z.pgrb2.0p25.f006" and query["dir"] == "/gfs.20240620/12/atmos"
    assert [query[k] for k in ("leftlon", "rightlon", "bottomlat", "toplat")] == ["250", "257", "31", "38"]
    assert {"lev_1000_mb", "lev_5_mb", "lev_surface", "var_HGT", "var_TMP", "var_UGRD", "var_VGRD"} <= set(query)
    assert "lev_surface" not in download._nomads_url(CYCLE, 6, Box.around(34.6, -106.8, 3), terrain=False)
    assert "filter_gfs_0p25_1hr.pl" in download._nomads_url(CYCLE, 7, Box.around(34.6, -106.8, 3), terrain=False)


def spaced_download(monkeypatch, tmp_path):
    """The requests of a download by 16 workers that may start one every 0.1 s."""
    monkeypatch.setitem(download._SOURCES, "nomads", replace(download._SOURCES["nomads"], interval=0.1))
    noaa = FakeNOAA(CYCLE)
    download_gfs(34, -106, LAUNCH, 3, half_width=1, source="nomads", workers=16, out=tmp_path, session=noaa)
    assert len(noaa.calls) > 4
    return noaa.calls


def test_nomads_requests_are_spaced_out(monkeypatch, tmp_path):
    """On a clock that stands still, because a busy computer ends every real wait late by another amount."""
    waits = []
    monkeypatch.setattr(download, "time", SimpleNamespace(time=time.time, monotonic=lambda: 1000.0))
    monkeypatch.setattr(download._Client, "_pause", lambda self, seconds: waits.append(seconds))
    calls = spaced_download(monkeypatch, tmp_path)
    assert sorted(waits) == pytest.approx(0.1 * np.arange(len(calls)), abs=1e-6)


def test_nomads_requests_wait_for_their_turn(monkeypatch, tmp_path):
    begin = time.monotonic()
    calls = spaced_download(monkeypatch, tmp_path)
    late = 0.05  # some computers read the time in steps of 0.016 s
    assert max(when for when, _ in calls) - begin > 0.1 * (len(calls) - 1) - late


def test_nomads_grids_that_run_south_to_north_are_read_too(tmp_path):
    noaa = FakeNOAA(CYCLE)
    noaa.north_first = False
    path = download_gfs(34, -106, LAUNCH, 2, half_width=1, source="nomads", out=tmp_path, session=noaa)
    assert_true_to_source(path, [2, 3, 4, 5])


def test_archive_folders_before_and_after_gfs_v16():
    assert download._folder(datetime(2021, 3, 22, 6, tzinfo=timezone.utc)) == "gfs.20210322/06"
    assert download._folder(datetime(2021, 3, 22, 12, tzinfo=timezone.utc)) == "gfs.20210322/12/atmos"


def test_touching_messages_are_fetched_together():
    index = download._parse_index(b"1:0:d:HGT:500 mb:f\n2:100:d:TMP:500 mb:f\n3:250:d:RH:500 mb:f\n"
                                  b"4:300:d:UGRD:500 mb:f\n5:400:d:UGRD:PV=2e-06 surface:f\n")
    assert download._byte_ranges(index, terrain=False) == [(0, 249), (300, 399)]


@pytest.mark.skipif(not os.environ.get("SHAB_LIVE_TESTS"), reason="set SHAB_LIVE_TESTS=1 to use the network")
def test_live_archive_download(monkeypatch, tmp_path):
    monkeypatch.undo()
    path = download_gfs(34.6, -106.8, "2022-08-22T14:00Z", 1, half_width=1, source="aws", out=tmp_path)
    f = Forecast.load(path)
    assert f.attrs["cycle"] == "2022-08-22T12:00:00Z" and len(f.times) == 2 and len(f.levels_hpa) == 30
    f.check_covers(34.6, -106.8, to_epoch("2022-08-22T14:00Z"))
    assert 5850 < f.data[0, 4, 4, list(f.levels_hpa).index(500), 0] < 6000
    assert latest_cycle(source="aws") > datetime.now(timezone.utc) - timedelta(days=1)
