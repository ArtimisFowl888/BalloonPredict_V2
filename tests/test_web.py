"""The dashboard's server: every route the page uses, and what it refuses."""

import io
import json
import shutil
import time
import zipfile
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

import shab.download  # noqa: E402
from shab.aprs import Fix  # noqa: E402
from shab.forecast import ForecastError, iso, to_epoch  # noqa: E402
from shab.web import app as web  # noqa: E402
from shab.web import live as web_live  # noqa: E402

HOME = "http://localhost:8000"
EXAMPLE = Path(__file__).parents[1] / "examples/shab14v"


@pytest.fixture
def client(tmp_path, monkeypatch):
    folder = tmp_path / "forecasts"
    folder.mkdir()
    monkeypatch.setattr(web, "FORECASTS", folder)
    monkeypatch.setattr(web, "EXAMPLE", EXAMPLE)
    monkeypatch.setattr(web, "DOWNLOADS", web.Downloads())
    monkeypatch.setattr(web, "LIVE", web.Live())
    yield TestClient(web.app, base_url=HOME)
    web.LIVE.stop()


@pytest.fixture
def mission(client):
    raw = client.get("/api/example").json()["mission"]
    raw["monte_carlo"]["members"] = 12
    return raw


def refused(reply, *words, status=400):
    assert reply.status_code == status, reply.text
    for word in words:
        assert word in reply.json()["detail"]


def track_file():
    return {"track": ("track.csv", (EXAMPLE / "track.csv").read_bytes())}


def temperature_log(offset_h=0.0):
    """A made-up logger file: internal air 30 C, with the logger's own column names and clock."""
    start = to_epoch("2022-08-22T14:30:00Z") + 3600 * offset_h
    rows = "".join(f"{iso(start + 600 * i)},{30 + i % 2}\n" for i in range(80))
    return ("log.csv", f"When,TC1\n{rows}".encode())


# --------------------------------------------------------------- page and form


def test_page_and_its_files_need_no_outside_host(client):
    page = client.get("/")
    assert page.status_code == 200 and "https://" not in page.text
    for name in ("main.js", "style.css", "vendor/leaflet.js", "vendor/leaflet.css", "vendor/leaflet-LICENSE"):
        assert client.get(f"/static/{name}").status_code == 200
    assert "default-src 'self'" in page.headers["content-security-policy"]


def test_setup_lists_parameters_presets_and_uncertainties(client):
    data = client.get("/api/setup").json()
    launch_time = next(p for p in data["parameters"] if p["name"] == "launch_time")
    assert launch_time["low"] is None  # minus infinity has no JSON
    assert data["presets"]["earthshab"]["legacy_physics"] == 1
    assert data["spread"]["launch_time"] == {"half": 300.0}


def test_forecast_list_survives_a_broken_file(client):
    shutil.copy(EXAMPLE / "forecast.nc", web.FORECASTS / "good.nc")
    (web.FORECASTS / "broken.nc").write_bytes(b"not a forecast")
    found = {f["file"]: f for f in client.get("/api/forecasts").json()}
    assert found["forecasts/good.nc"]["cycle"] == "2022-08-22T12:00:00Z" and found["forecasts/good.nc"]["time_steps"] == 7
    assert "Cannot be read" in found["forecasts/broken.nc"]["error"]
    assert found[web.EXAMPLE_FORECAST]["example"]


def test_mission_file_round_trip(client, mission):
    mission["balloon"][0]["name"] = 'A "quoted" name \\ é'
    mission["parameters"]["absorptivity"] = 0.9
    text = client.post("/api/mission/write", json=mission).text
    assert client.post("/api/mission/read", content=text).json() == {"mission": mission, "note": ""}


def test_mission_file_problems_are_explained(client, mission):
    refused(client.post("/api/mission/read", content="this is = = not toml"), "not a valid mission file")
    refused(client.post("/api/mission/read", content='[parameters]\nabsorbtivity = 1\n'), "Did you mean 'absorptivity'?")
    mission["forecast"]["file"] = "elsewhere/gfs.nc"
    answer = client.post("/api/mission/read", content=client.post("/api/mission/write", json=mission).content).json()
    assert answer["mission"]["forecast"]["file"] == "" and "elsewhere/gfs.nc" in answer["note"]


def test_elevation_comes_from_the_forecast_terrain(client):
    ask = {"forecast": web.EXAMPLE_FORECAST, "lat": 34.64, "lon": -106.83}
    assert 1300 < client.get("/api/elevation", params=ask).json()["elevation"] < 1900
    refused(client.get("/api/elevation", params={**ask, "lat": 60}), "outside the forecast area")


# --------------------------------------------------------------- runs


def test_run_returns_tracks_areas_and_exports(client, mission):
    data = client.post("/api/run", json={"mission": mission}).json()
    flight, = data["flights"]
    assert data["count"] == 13 and flight["summary"]["status"] == "landed"
    assert 15_000 < flight["summary"]["float_alt"] < 25_000
    assert len({len(column) for column in flight["series"].values()}) == 1 and len(flight["series"]["time"]) <= web.SERIES_POINTS
    assert set(flight["area"]["ellipses"]) == {"50", "90"} and len(flight["area"]["points"]) == flight["area"]["landed"]

    get = lambda kind: client.get(f"/api/results/{data['id']}/{kind}")  # noqa: E731
    names = zipfile.ZipFile(io.BytesIO(get("csv").content)).namelist()
    assert {"SHAB14-V.csv", "landings.csv", "flights.kml", "mission.toml"} <= set(names)
    assert get("kml").text.startswith("<?xml") and get("geojson").json()["type"] == "FeatureCollection"
    assert client.post("/api/mission/read", content=get("toml").content).json()["mission"] == mission
    refused(client.get("/api/results/0000/kml"), "Run it again", status=404)
    refused(get("exe"), "Run it again", status=404)


def test_outlook_leaves_out_days_the_forecast_does_not_cover(client, mission):
    data = client.post("/api/run", json={"mission": mission, "mode": "outlook", "days": 3}).json()
    assert [f["variant"] for f in data["flights"]] == ["2022-08-22T14:37:00Z"]
    assert len(data["skipped"]) == 2 and "outside the forecast" in data["skipped"][0]
    refused(client.post("/api/run", json={"mission": mission, "mode": "outlook", "days": 99}), "between 1 and 16 days")


def test_sweep_flies_every_value_once(client, mission):
    body = {"mission": mission, "mode": "sweep", "name": "payload_mass", "values": [0.5, 1.5, 0.5]}
    flights = client.post("/api/run", json=body).json()["flights"]
    assert [f["variant"] for f in flights] == [0.5, 1.5] and {f["balloon"] for f in flights} == {"SHAB14-V"}
    assert flights[0]["summary"]["float_alt"] > flights[1]["summary"]["float_alt"]
    refused(client.post("/api/run", json={**body, "values": []}), "at least one value")
    refused(client.post("/api/run", json={**body, "name": "payload_mas"}), "payload_mass")


def test_unusable_missions_give_plain_messages(client, mission):
    run = lambda raw: client.post("/api/run", json={"mission": raw})  # noqa: E731
    balloon = mission["balloon"][0]
    refused(run({**mission, "balloon": []}), "no balloons")
    refused(run({**mission, "balloon": [{**balloon, "launch": "2030-01-01T00:00:00Z"}]}), "SHAB14-V", "outside the forecast")
    refused(run({**mission, "balloon": [{**balloon, "launch": "tomorrow"}]}), "tomorrow")
    refused(run({**mission, "parameters": {"absorptivity": 7}}), "sensible range")
    refused(run({**mission, "forecast": {"file": ""}}), "Choose a forecast")
    wrong_values = ({"simulation": {"hours": "long"}}, {"monte_carlo": {"members": -5}}, {"preset": ["shab"]})
    for nonsense in (None, 3, {"balloon": "x"}, *({**mission, **wrong} for wrong in wrong_values)):
        assert run(nonsense).status_code == 400
    assert client.post("/api/run", json=[1, 2]).status_code == 400


def test_runs_are_capped(client, mission):
    mission["monte_carlo"]["members"] = web.MAX_FLIGHTS + 1
    refused(client.post("/api/run", json={"mission": mission}), "The limit is")
    mission["monte_carlo"]["members"] = web.MAX_FLIGHTS
    mission["simulation"]["hours"] = 240
    refused(client.post("/api/run", json={"mission": mission}), "memory")


def test_old_results_are_forgotten(client, mission, monkeypatch):
    monkeypatch.setattr(web, "MAX_KEPT_FLIGHTS", 20)
    first, second = (client.post("/api/run", json={"mission": mission}).json()["id"] for _ in range(2))
    assert client.get(f"/api/results/{first}/toml").status_code == 404
    assert client.get(f"/api/results/{second}/toml").status_code == 200


def test_nan_becomes_null():
    data = {"a": np.array([1.0, np.nan]), "b": np.float64("inf"), "c": (np.int64(3), "x", None, True)}
    assert json.loads(web._json(data).body) == {"a": [1.0, None], "b": None, "c": [3, "x", None, True]}


# --------------------------------------------------------------- comparing with a flight


def test_compare_with_a_track(client, mission):
    form = {"mission": json.dumps(mission), "balloon": "SHAB14-V"}
    data = client.post("/api/flight/compare", data=form, files=track_file()).json()
    assert {m["quantity"].split(" (")[0] for m in data["metrics"]} >= {"ascent rate", "float altitude"}
    assert data["temperatures"] == [] and len(data["measured"]["time"]) == len(data["measured"]["model_T_surface_C"])
    refused(client.post("/api/flight/compare", data={**form, "balloon": "other"}, files=track_file()), "No balloon called 'other'")
    refused(client.post("/api/flight/compare", data=form, files={"track": ("x.csv", b"a,b\n1,2\n")}), "No time column", "a, b")
    refused(client.post("/api/flight/compare", data=form, files={"track": ("x.csv", b"")}), "CSV table")
    refused(client.post("/api/flight/compare", data=form), "track")


def test_temperature_log_with_its_own_columns_and_clock(client, mission):
    options = json.dumps({"columns": {"time": "When", "T_internal": "TC1"}, "add_hours": 6})
    seen = client.post("/api/flight/inspect", data={"options": options}, files={"file": temperature_log(-6)}).json()
    assert seen["columns"] == ["When", "TC1"] and seen["rows"] == 80 and seen["takeoff"] is None
    form = {"mission": json.dumps(mission), "balloon": "SHAB14-V", "sensor_options": options}
    data = client.post("/api/flight/compare", data=form, files={**track_file(), "sensors": temperature_log(-6)}).json()
    assert {row["phase"] for row in data["temperatures"]} == {"ascent", "float", "descent", "all"}
    assert 29.9 < data["measured"]["T_internal_C"][100] < 31.1
    options = json.dumps({"columns": {"time": "When", "T_internal": "TC9"}})
    files = {**track_file(), "sensors": temperature_log()}
    refused(client.post("/api/flight/compare", data={**form, "sensor_options": options}, files=files), "TC9")


def test_inspect_finds_the_launch(client):
    seen = client.post("/api/flight/inspect", files={"file": track_file()["track"]}).json()
    assert seen["found"]["lon"] == "lng" and seen["takeoff"]["time"].startswith("2022-08-22T14:3")
    assert 1500 < seen["takeoff"]["elevation"] < 1600


def test_fit_returns_values_and_toml(client, mission):
    form = {"mission": json.dumps(mission), "balloon": "SHAB14-V", "names": "drag_ascent"}
    data = client.post("/api/flight/fit", data=form, files=track_file()).json()
    row, = data["table"]
    assert row["before"] == 1.5 and row["after"] != 1.5 and row["uncertainty"] > 0
    assert data["misfit_after"] < data["misfit_before"] and "drag_ascent" in data["toml"]
    refused(client.post("/api/flight/fit", data={**form, "names": ""}, files=track_file()), "at least one")
    refused(client.post("/api/flight/fit", data={**form, "names": "launch_time"}, files=track_file()), "launch itself")


# --------------------------------------------------------------- live tracking


class Radio:
    """Stands in for the APRS network: gives out what the test puts in ``heard``."""

    name, heard = "the test", []

    def __init__(self, calls, *_login_or_key):
        self.calls, self.problem = calls, ""

    def poll(self, wait):
        time.sleep(0.01)
        out, Radio.heard = Radio.heard, []
        return out

    def close(self):
        self.closed = True


@pytest.fixture
def radio(monkeypatch):
    monkeypatch.setattr(Radio, "heard", [])
    monkeypatch.setattr(web_live, "AprsIs", Radio)
    monkeypatch.setattr(web_live, "AprsFi", Radio)
    return Radio


def live_until(client, ready, seconds=30):
    """Ask for the state, the way the page does, until ``ready`` says it has come."""
    for _ in range(int(20 * seconds)):
        state = client.get("/api/live").json()
        if ready(state):
            return state
        time.sleep(0.05)
    raise AssertionError(f"Nothing came: {state}")


def test_replay_of_the_example(client):
    assert client.get("/api/live").json() == {"version": "", "running": False, "balloons": []}
    assert client.get("/api/results/live/toml").status_code == 404
    assert client.post("/api/live/start", json={"source": "replay", "speed": 600, "every_min": 60}).status_code == 200
    state = live_until(client, lambda s: s["balloons"] and s["balloons"][0]["history"])
    balloon, = state["balloons"]
    assert balloon["name"] == "SHAB14-V" and balloon["phase"] == "climbing" and balloon["error"] == ""
    assert balloon["next"]["landing"]["lat"] and balloon["next"]["area"] and balloon["plan"]["landing"]["lat"]
    assert len(balloon["track"]["time"]) == len(balloon["track"]["alt"]) > 1
    assert client.get("/api/results/live/toml").status_code == 200
    assert not client.post("/api/live/stop").json()["running"]
    state = client.get("/api/live").json()
    again = client.get("/api/live", params={"seen": state["version"]}).json()
    assert again["version"] == state["version"] and "balloons" not in again


def test_two_balloons_followed_at_once(client, mission, radio):
    mission["balloon"].append({**mission["balloon"][0], "name": "second"})
    launch = to_epoch("2022-08-22T14:37:00Z")
    calls = {"SHAB14-V": "KI5ABC-7", "second": "ki5abc-8"}
    reply = client.post("/api/live/start", json={"source": "aprs-is", "mission": mission, "calls": calls, "login": "KI5ABC"})
    assert reply.status_code == 200, reply.text
    for i in range(30):
        for call, lon in (("KI5ABC-7", -106.83), ("KI5ABC-8", -106.80)):
            radio.heard.append(Fix(call, launch + 30 * i, 34.64, lon + 0.001 * i, 1500 + 60.0 * i))
    web.LIVE.tracker.every = 0
    state = live_until(client, lambda s: all(b["history"] for b in s["balloons"]))
    assert [b["call"] for b in state["balloons"]] == ["KI5ABC-7", "KI5ABC-8"]
    assert {b["phase"] for b in state["balloons"]} == {"climbing"}
    kml = client.get("/api/results/live/kml").text
    assert "SHAB14-V" in kml and "second" in kml


def test_an_earlier_track_can_be_added(client, mission, radio):
    form = {"balloon": "SHAB14-V"}
    refused(client.post("/api/live/earlier", data=form, files=track_file()), "Start tracking first")
    start = {"source": "aprs.fi", "mission": mission, "calls": {"SHAB14-V": "KI5ABC-7"}, "key": "1.x"}
    assert client.post("/api/live/start", json=start).status_code == 200
    assert client.post("/api/live/earlier", data=form, files=track_file()).status_code == 200
    state = live_until(client, lambda s: s["balloons"][0]["history"])
    assert len(state["balloons"][0]["track"]["time"]) > 600
    refused(client.post("/api/live/earlier", data={"balloon": "other"}, files=track_file()), "'other'")
    assert client.post("/api/live/start", json=start).status_code == 200  # starting again keeps what was heard
    assert client.get("/api/live").json()["balloons"][0]["last"]["alt"]


def test_unusable_live_requests_are_explained(client, mission, radio):
    good = {"source": "aprs-is", "mission": mission, "calls": {"SHAB14-V": "KI5ABC-7"}}
    for change, words in (({"source": "carrier pigeon"}, "Choose where"), ({"calls": {}}, "at least one"), ({"calls": 7}, "could not be read"),
                          ({"calls": {"other": "KI5ABC-7"}}, "'other'"), ({"calls": {"SHAB14-V": "two words"}}, "callsign"),
                          ({"every_min": 0}, "1 to 60"), ({"speed": 1e9}, "1 to 600"), ({"every_min": "soon"}, "could not be read")):
        refused(client.post("/api/live/start", json=good | change), words)
    assert client.get("/api/live").json()["balloons"] == []


# --------------------------------------------------------------- what is refused


@pytest.mark.parametrize("name", ["../secret.nc", "/etc/passwd", "forecasts/../../secret.nc", "secret.nc", "..\\secret.nc"])
def test_only_listed_forecasts_can_be_opened(client, mission, name):
    shutil.copy(EXAMPLE / "forecast.nc", web.FORECASTS.parent / "secret.nc")
    mission["forecast"]["file"] = name
    refused(client.post("/api/run", json={"mission": mission}), "no forecast")
    refused(client.get("/api/elevation", params={"forecast": name, "lat": 34.6, "lon": -106.8}), "no forecast")
    assert client.get(f"/static/{name}").status_code == 404


def test_other_web_sites_are_refused(client, mission):
    for origin in ("https://evil.example", "null", "http://localhost:9999"):
        refused(client.post("/api/run", json={"mission": mission}, headers={"Origin": origin}), "another web site", status=403)
    assert client.post("/api/mission/write", json=mission, headers={"Origin": HOME}).status_code == 200
    refused(client.get("/api/setup", headers={"Host": "evil.example"}), "own name", status=403)


def test_large_uploads_are_refused(client):
    refused(client.post("/api/mission/read", content=b"#" * (web.MAX_UPLOAD + 200_000)), "larger than 20 MB", status=413)


# --------------------------------------------------------------- downloads

ORDER = {"source": "nomads", "lat": 34.6, "lon": -106.8, "start": "2026-06-21T14:00", "hours": 18, "half_width": 8}


def finish(client):
    for _ in range(100):
        job = client.get("/api/download").json()
        if job["state"] != "running":
            return job
        time.sleep(0.02)
    raise AssertionError(f"still running: {job}")


def test_download_success(client, monkeypatch):
    asked = {}

    def fake(out, progress, **request):
        asked.update(request)
        progress(1, 2, "half")
        progress(2, 2, "all")
        return Path(shutil.copy(EXAMPLE / "forecast.nc", out / "gfs_new.nc"))

    monkeypatch.setattr(shab.download, "download_gfs", fake)
    assert client.post("/api/download", json=ORDER).status_code == 200
    job = finish(client)
    assert (job["state"], job["file"], job["done"]) == ("done", "forecasts/gfs_new.nc", 2)
    assert asked["source"] == "nomads" and asked["start"] == to_epoch(ORDER["start"])
    assert "forecasts/gfs_new.nc" in [f["file"] for f in client.get("/api/forecasts").json()]


def test_download_failure_is_reported(client, monkeypatch):
    def fake(out, progress, **request):
        progress(3, 3, "all")
        raise ForecastError("NOAA NOMADS: it refused the request.")

    monkeypatch.setattr(shab.download, "download_gfs", fake)
    client.post("/api/download", json=ORDER)
    job = finish(client)
    assert (job["state"], job["message"]) == ("failed", "NOAA NOMADS: it refused the request.")


def test_download_can_be_stopped_and_runs_alone(client, monkeypatch):
    def fake(out, progress, **request):
        for i in range(500):
            progress(i, 1000, "going")
            time.sleep(0.01)

    monkeypatch.setattr(shab.download, "download_gfs", fake)
    client.post("/api/download", json=ORDER)
    refused(client.post("/api/download", json=ORDER), "already running")
    client.post("/api/download/stop", json={})
    assert finish(client)["state"] == "stopped"


def test_download_never_falls_back_to_aws(client):
    refused(client.post("/api/download", json={**ORDER, "source": "auto"}), "nomads or aws")
    refused(client.post("/api/download", json={**ORDER, "hours": 9999}), "384 hours")
    refused(client.post("/api/download", json={**ORDER, "start": "soon"}), "start time")
