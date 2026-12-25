"""Files for other programs: parse them the way those programs would."""

import json
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
import pytest

from shab import export
from shab.config import Balloon, Mission
from shab.forecast import Forecast, to_epoch
from shab.simulate import run

from conftest import MORNING

NAMES = ("a/b", "a_b", "A_B", 'Größe <&> "日本" \'x\'', "landings", "..", "../../etc/passwd")
KML = "{http://www.opengis.net/kml/2.2}"


@pytest.fixture(scope="module")
def result(calm):
    balloons = [Balloon(name, MORNING, 35.0, -106.0 + i / 10, 1500.0) for i, name in enumerate(NAMES)]
    return run(Mission(balloons, hours=16, step_s=20.0, members=12), calm)


@pytest.fixture(scope="module")
def folder(result, tmp_path_factory):
    folder = tmp_path_factory.mktemp("parent") / "out"
    written = export.write_all(result, folder)
    assert sorted(written) == sorted(folder.iterdir())  # all listed, nothing listed twice, nothing outside
    assert len(list(folder.parent.iterdir())) == 1
    return folder


def test_every_balloon_keeps_its_own_file(result, folder):
    files = sorted(p.name for p in folder.glob("*.csv") if p.name != "landings.csv")
    assert len(files) == len({name.lower() for name in files}) == len(NAMES)
    starts = {round(pd.read_csv(folder / name).lon[0], 1) for name in files}
    assert starts == {round(-106 + i / 10, 1) for i in range(len(NAMES))}


def test_flight_csv_reads_back(result, folder):
    table = pd.read_csv(folder / "a_b.csv", parse_dates=["time"])
    flight = result.nominal["a/b"]
    assert table.altitude_m.to_numpy() == pytest.approx(flight["alt"], abs=1e-4)
    assert table.time[0] == pd.Timestamp("2024-06-21T14:00Z")
    assert table.T_internal_C.to_numpy() == pytest.approx(flight["T_internal"] - 273.15, abs=1e-4)


def test_geojson(result, folder):
    data = json.loads((folder / "flights.geojson").read_text(encoding="utf-8"), parse_constant=pytest.fail)
    assert data["type"] == "FeatureCollection"
    by = {(f["properties"]["balloon"], f["properties"]["kind"]): f["geometry"] for f in data["features"]}
    assert {name for name, _ in by} == set(NAMES)
    for i, name in enumerate(NAMES):
        track, landing, area = by[name, "track"], by[name, "landing"], by[name, "90% landing area"]
        assert track["type"] == "LineString" and track["coordinates"][0] == [round(-106 + i / 10, 5), 35.0, 1500]  # lon first
        assert max(c[2] for c in track["coordinates"]) > 18_000
        assert landing["type"] == "Point" and landing["coordinates"][0] > -105
        (ring,) = area["coordinates"]
        assert ring[0] == ring[-1] and len(ring) > 20
        assert np.mean(ring, axis=0) == pytest.approx(landing["coordinates"], abs=1.0)


def test_kml(folder):
    root = ET.parse(folder / "flights.kml").getroot()
    folders = root.findall(f"{KML}Document/{KML}Folder")
    assert [f.find(f"{KML}name").text for f in folders] == list(NAMES)
    for f in folders:
        track, landing, *areas = f.findall(f"{KML}Placemark")
        lon, lat, alt = map(float, track.find(f".//{KML}coordinates").text.split()[0].split(","))
        assert (lat, alt) == (35, 1500) and -107 < lon < -105
        assert "landing 2024-06-22T0" in landing.find(f"{KML}name").text
        assert len(areas) == 2 and all(len(a.find(f"{KML}Style/{KML}LineStyle/{KML}color").text) == 8 for a in areas)


def test_summary_and_landings(result, folder):
    summary = json.loads((folder / "summary.json").read_text(encoding="utf-8"), parse_constant=pytest.fail)
    assert set(summary["balloons"]) == set(NAMES) and summary["forecast"]["source"] == "uniform"
    one = summary["balloons"]["landings"]
    assert one["status"] == "landed" and one["landing_area"]["members"] == 12
    landings = pd.read_csv(folder / "landings.csv")
    assert len(landings) == 12 * len(NAMES)
    assert (landings.groupby("balloon").member.max() == 12).all()
    down = landings[landings.status == "landed"]
    assert down.time.notna().all() and (down.max_altitude_m > 1500).all()


def test_a_flight_that_never_landed(calm, tmp_path):
    mission = Mission([Balloon("stuck", MORNING, 35, -106, 1500, {"payload_mass": 50})], hours=2, members=3)
    export.write_all(run(mission, calm), tmp_path)
    data = json.loads((tmp_path / "flights.geojson").read_text())
    assert [f["properties"]["kind"] for f in data["features"]] == ["track"]
    ET.parse(tmp_path / "flights.kml")
    assert pd.read_csv(tmp_path / "landings.csv").time.isna().all()


def test_members_without_samples_are_listed(tmp_path):
    """Members can draw a launch after the end of the forecast."""
    calm = Forecast.uniform(hours=12, start="2024-06-21T00:00Z")
    mission = Mission([Balloon("late", to_epoch("2024-06-21T11:59Z"), 35, -106, 1500)], hours=2, members=20)
    table = export.landings(run(mission, calm))
    assert len(table) == 20 and (table.max_altitude_m == 1500).all()
