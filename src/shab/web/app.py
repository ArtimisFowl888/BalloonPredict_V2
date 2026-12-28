"""The dashboard's server: a thin JSON layer over the functions the command line uses.

It is meant for one user on their own machine (``shab serve`` listens on localhost), so it
keeps recent results in memory and has no accounts. It still distrusts what it is sent:
other web sites open in the same browser must not be able to use it, and file names are
only ever looked up in the list of forecast files, never opened as paths.
"""

from __future__ import annotations

import io
import ipaddress
import json
import logging
import math
import secrets
import socket
import tempfile
import threading
import time
import zipfile
from collections import OrderedDict
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np
import pandas as pd
import tomllib
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import config, engine, export, flightdata
from ..aprs import AprsError
from ..compare import Case, compare, fit, replay
from ..config import Mission
from ..flightdata import KELVIN, SENSORS, FlightDataError, SensorLog, Track, read_sensors, read_track, takeoff_time
from ..forecast import Forecast, ForecastError, iso, to_epoch
from ..params import DTYPE, LAUNCH_NAMES, SPECS, ParameterError, make
from ..simulate import MEMBER_OUTPUT_S, Flight, Result, load_forecast, run, warm_up
from .downloads import Downloads
from .live import Live
from .missionfile import to_dict, to_toml

STATIC = Path(__file__).parent / "static"
FORECASTS = Path("forecasts")
EXAMPLE = next((p for p in (Path("examples/shab14v"), Path(__file__).parents[3] / "examples/shab14v") if p.is_dir()), None)
EXAMPLE_FORECAST = "examples/shab14v/forecast.nc"

MAX_FLIGHTS = 20_000
MAX_SAMPLES = 6_000_000      # recorded points of one run, about 1 GB
MAX_BALLOONS = 200
MAX_KEPT_FLIGHTS = 5_000     # older results are dropped beyond this
MAX_UPLOAD = 20_000_000      # bytes
SERIES_POINTS = 400          # a chart cannot show more
MAP_POINTS = 1_000

# One heavy job at a time: a run already uses every core, and two would double the memory.
WORK = threading.Lock()
DOWNLOADS = Downloads()
LIVE = Live()
RESULTS: OrderedDict[str, Result] = OrderedDict()
READY = {"ready": False, "error": ""}
log = logging.getLogger("shab.web")


@asynccontextmanager
async def _lifespan(_app):
    threading.Thread(target=_prepare, daemon=True).start()
    yield


def _prepare():
    """Read the forecast list and compile the kernels before the first run needs them."""
    try:
        forecasts()
        with WORK:
            warm_up()
            t = to_epoch("2024-06-21T12:00Z") + np.array([0.0, 60.0])
            replay(make().astype(DTYPE), Forecast.uniform(hours=24), Track(t, t * 0 + 35, t * 0 - 106, t * 0, SensorLog()))
        READY["ready"] = True
    except Exception as exc:
        log.exception("The simulator could not be prepared")
        READY["error"] = f"The simulator could not be prepared: {exc}"


app = FastAPI(title="shab", lifespan=_lifespan, docs_url=None, redoc_url=None)
app.add_middleware(GZipMiddleware, minimum_size=2000)


# ------------------------------------------------------------- answers and refusals


def _plain(value):
    """Data that JSON can hold: arrays become lists, and NaN or infinity becomes null."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, pd.DataFrame):
        return _plain(value.to_dict("records"))
    if isinstance(value, np.ndarray | np.generic):
        value = value.tolist()
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


def _json(data, status: int = 200) -> Response:
    return Response(json.dumps(_plain(data), allow_nan=False), status, media_type="application/json")


def _attachment(content, name: str, media_type: str) -> Response:
    return Response(content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.exception_handler(ParameterError)
@app.exception_handler(ForecastError)
@app.exception_handler(FlightDataError)
@app.exception_handler(AprsError)
async def _bad_input(_request, exc):
    return _json({"detail": str(exc)}, 400)


@app.exception_handler(RequestValidationError)
async def _bad_request(_request, exc):
    problem = exc.errors()[0]
    return _json({"detail": f"The request is incomplete: {problem['loc'][-1]}: {problem['msg']}."}, 400)


@app.exception_handler(Exception)
async def _bug(_request, exc):
    problem = f"Something went wrong in the server ({type(exc).__name__}: {exc}). The terminal has the details."
    return _json({"detail": problem}, 500)


def _own_host(name: str | None) -> bool:
    """Whether a Host header names this machine. A web site that points its own name at 127.0.0.1 does not."""
    try:
        return bool(ipaddress.ip_address(name or ""))
    except ValueError:
        return name in ("localhost", socket.gethostname().lower()) or (name or "").split(".")[0] == socket.gethostname().lower()


def _refusal(request: Request) -> tuple[int, str] | None:
    if not _own_host(request.url.hostname):
        return 403, "This server only answers under this computer's own name or address."
    if request.method in ("GET", "HEAD"):
        return None
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc != request.headers.get("host"):
        return 403, "This request came from another web site and was refused."
    if int(request.headers.get("content-length") or MAX_UPLOAD + 1) > MAX_UPLOAD + 100_000:
        return 413, f"The upload is larger than {MAX_UPLOAD / 1e6:.0f} MB, or its size was not given."
    return None


@app.middleware("http")
async def _guard(request: Request, call_next):
    refused = _refusal(request)
    response = _json({"detail": refused[1]}, refused[0]) if refused else await call_next(request)
    response.headers["Cache-Control"] = "no-cache"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: https://tile.openstreetmap.org; frame-ancestors 'none'; object-src 'none'")
    return response


# ----------------------------------------------------------------------- the page


@app.get("/")
def page():
    return FileResponse(STATIC / "index.html")


@app.get("/api/status")
def status():
    return READY


@app.get("/api/setup")
def setup():
    """Everything the form needs to build itself."""
    return _json({
        "parameters": [{**s._asdict(), "per_flight": s.name in LAUNCH_NAMES} for s in SPECS],
        "presets": {name: config.preset(name) for name in config.PRESETS},
        "spread": {k: {"half": s.half} if s.half else {"std": s.std} for k, s in config.DEFAULT_SPREAD.items()},
        "sensors": SENSORS, "folder": str(FORECASTS.resolve()), "example": EXAMPLE is not None,
        "limits": {"flights": MAX_FLIGHTS, "balloons": MAX_BALLOONS, "upload_MB": MAX_UPLOAD / 1e6},
    })


# ---------------------------------------------------------------------- forecasts


def _forecast_files() -> dict[str, Path]:
    """The forecasts that may be opened, by the name the page uses for them. Newest first, the example last."""
    files = sorted(FORECASTS.glob("*.nc"), key=lambda p: p.stat().st_mtime, reverse=True)
    names = {f"{FORECASTS.name}/{p.name}": p for p in files}
    return names | ({EXAMPLE_FORECAST: EXAMPLE / "forecast.nc"} if EXAMPLE else {})


def _forecast(name: str) -> Forecast:
    """Open a forecast by name. Call with WORK held."""
    if not name:
        raise ForecastError("Choose a forecast first, or download one.")
    path = _forecast_files().get(name)
    if path is None:
        raise ForecastError(f"There is no forecast '{name}' in the forecasts folder. Choose one from the list, or download one.")
    return load_forecast(path)


@lru_cache(maxsize=256)
def _description(path: Path, modified: float) -> dict:
    try:
        with WORK:
            forecast = load_forecast(path)
        return {**forecast.describe(), "cycle": forecast.attrs.get("cycle"), "error": None}
    except Exception as exc:  # one unreadable file must not hide the others
        return {"error": f"Cannot be read: {exc}"}


@app.get("/api/forecasts")
def forecasts():
    return _json([{"file": name, "size_MB": path.stat().st_size / 1e6, "example": name == EXAMPLE_FORECAST,
                   **_description(path, path.stat().st_mtime)} for name, path in _forecast_files().items()])


@app.get("/api/elevation")
def elevation(forecast: str, lat: float, lon: float):
    """Terrain height in the forecast, a starting value for a launch site picked on the map."""
    with WORK:
        chosen = _forecast(forecast)
        if chosen.orog is None:
            return {"elevation": None}
        chosen.check_covers(lat, lon, chosen.times[0])
        return _json({"elevation": engine.terrain(chosen.grid, lat, chosen.wrap_lon(lon))})


@app.get("/api/download")
def download_status():
    return DOWNLOADS.status()


@app.post("/api/download")
def download_start(body: dict):
    if body.get("source") not in ("nomads", "aws"):
        raise ForecastError("Choose where to download from: nomads or aws.")
    try:
        numbers = {k: float(body[k]) for k in ("lat", "lon", "hours", "half_width")}
        start, step = to_epoch(body["start"]), int(body.get("step_hours") or 1)
    except (KeyError, TypeError, ValueError) as exc:
        raise ForecastError(f"The download needs a place, a start time, a length and an area: {exc}.") from None
    if not (0 < numbers["hours"] <= 384 and 1 <= numbers["half_width"] <= 30):
        raise ForecastError("Ask for at most 384 hours, and an area of 1 to 30 degrees around the launch site.")
    DOWNLOADS.start(FORECASTS, source=body["source"], start=start, step_hours=step, **numbers)
    return DOWNLOADS.status()


@app.post("/api/download/stop")
def download_stop():
    DOWNLOADS.stop()
    return DOWNLOADS.status()


# ----------------------------------------------------------------------- missions


def _mission(raw) -> Mission:
    """The mission in a request, or a plain message about what is wrong with it."""
    try:
        return config.from_dict(raw)
    except ParameterError:
        raise
    except (TypeError, ValueError, AttributeError) as exc:
        raise ParameterError(f"The mission could not be read: {exc}.") from None


def _check_size(mission: Mission):
    balloons, hours = len(mission.balloons), mission.hours
    if balloons > MAX_BALLOONS:
        raise ParameterError(f"{balloons} balloons are too many for one run. The limit is {MAX_BALLOONS}.")
    if balloons * mission.members > MAX_FLIGHTS:
        raise ParameterError(f"{balloons} balloons x {mission.members} flights each is {balloons * mission.members} flights. "
                             f"The limit is {MAX_FLIGHTS}. Use fewer flights per balloon.")
    samples = balloons * hours * 3600 * (1 / mission.output_s + mission.members / max(mission.output_s, MEMBER_OUTPUT_S))
    if samples > MAX_SAMPLES:
        raise ParameterError("This run would not fit in memory. Use fewer flights per balloon or fewer hours.")


@app.post("/api/mission/read")
async def mission_read(request: Request):
    """A mission file as form data. Its forecast is matched by name with the ones in the list."""
    try:
        raw = tomllib.loads((await request.body()).decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ParameterError(f"This is not a valid mission file: {exc}") from None
    mission = _mission(raw)
    wanted, files = mission.forecast_file, _forecast_files()
    if wanted not in files:
        same_name = (name for name in files if Path(name).name == Path(wanted).name and name != EXAMPLE_FORECAST)
        mission.forecast_file = next(same_name, "")
    note = f"The mission uses the forecast '{wanted}', which is not in the list. Choose another one." if wanted else ""
    return _json({"mission": to_dict(mission), "note": "" if mission.forecast_file else note})


@app.post("/api/mission/write")
def mission_write(body: dict):
    return _attachment(to_toml(_mission(body)), "mission.toml", "application/toml")


def _example_mission() -> Mission:
    if EXAMPLE is None:
        raise ParameterError("The example is not installed with this copy of shab.")
    mission = config.load(EXAMPLE / "mission.toml")
    mission.forecast_file = EXAMPLE_FORECAST
    return mission


@app.get("/api/example")
def example():
    return _json({"mission": to_dict(_example_mission()), "note": ""})


@app.get("/api/example/track.csv")
def example_track():
    if EXAMPLE is None:
        raise FlightDataError("The example is not installed with this copy of shab.")
    return FileResponse(EXAMPLE / "track.csv", media_type="text/csv")


# --------------------------------------------------------------------------- runs


def _variants(mission: Mission, forecast: Forecast, body: dict) -> tuple[Mission, list[tuple[str, object]], list[str]]:
    """The flights to compute, what each one stands for (balloon, day or value), and what had to be left out."""
    mode = body.get("mode", "plan")
    if mode == "plan":
        return mission, [(b.name, None) for b in mission.balloons], []
    try:
        if mode == "outlook":
            days = int(body.get("days", 5))
            if not 1 <= days <= 16:
                raise ParameterError("Compare between 1 and 16 days.")
            flights = config.outlook(mission, days)
            labels = [(b.name, d) for d in range(days) for b in mission.balloons]
        elif mode == "sweep":
            name, values = str(body.get("name", "")), list(dict.fromkeys(float(v) for v in body.get("values", [])))
            if not values:
                raise ParameterError("Give at least one value to compare.")
            flights = config.sweep(mission, name, values[:MAX_BALLOONS + 1])
            labels = [(b.name, v) for b in mission.balloons for v in values[:MAX_BALLOONS + 1]]
        else:
            raise ParameterError(f"Unknown kind of run '{mode}'.")
    except (TypeError, ValueError) as exc:
        raise ParameterError(str(exc)) from None
    if mode == "sweep":
        return flights, labels, []
    labels = [(name, iso(b.launch)) for b, (name, _) in zip(flights.balloons, labels)]
    kept, skipped = [], []
    for balloon, label in zip(flights.balloons, labels):
        try:
            forecast.check_covers(balloon.lat, balloon.lon, balloon.launch)
            kept.append((balloon, label))
        except ForecastError as exc:
            skipped.append(f"{balloon.name}: {exc}")
    if not kept:
        raise ForecastError(skipped[0])
    return flights.with_(balloons=[b for b, _ in kept]), [label for _, label in kept], skipped


def _thin(count: int, wanted: int) -> np.ndarray:
    """Evenly spread indices that keep the first and the last."""
    return np.unique(np.linspace(0, count - 1, min(count, wanted)).round().astype(int))


def _series(flight: Flight) -> dict:
    """The flight as columns for the charts, thinned to what a screen can show, in Celsius."""
    pick = _thin(len(flight.time), SERIES_POINTS)
    out = {"time": flight.time[pick].round()}
    out |= {key: flight[key][pick].round(digits) for key, digits in (("lat", 5), ("lon", 5), ("alt", 1), ("climb", 3))}
    return out | {key: (flight[key][pick] - KELVIN).round(2) for key in SENSORS}


def _keep(result: Result) -> str:
    """Remember a result for the export buttons, and forget the oldest ones when they add up."""
    key = secrets.token_hex(8)
    RESULTS[key] = result
    size = lambda: sum(1 + r.mission.members for r in RESULTS.values() for _ in r.nominal)  # noqa: E731
    while len(RESULTS) > 1 and (size() > MAX_KEPT_FLIGHTS or len(RESULTS) > 10):
        RESULTS.popitem(last=False)
    return key


@app.post("/api/run")
def run_mission(body: dict):
    """Fly a mission as planned, on several days ("outlook"), or with several values ("sweep")."""
    mission = _mission(body.get("mission"))
    with WORK:
        forecast = _forecast(mission.forecast_file)
        mission, labels, skipped = _variants(mission, forecast, body)
        _check_size(mission)
        begin = time.perf_counter()
        result = run(mission, forecast)
        seconds = time.perf_counter() - begin
        key = _keep(result)
    flights = []
    for (name, flight), (balloon, variant) in zip(result.nominal.items(), labels):
        area = result.landing_area(name)
        area["points"] = [area["points"][i] for i in _thin(len(area["points"]), MAP_POINTS)] if area["points"] else []
        flights.append({"name": name, "balloon": balloon, "variant": variant, "launch": flight.launch,
                        "site": [float(flight.parameters["launch_lat"]), float(flight.parameters["launch_lon"])],
                        "summary": flight.summary(), "area": area, "series": _series(flight)})
    return _json({"id": key, "seconds": seconds, "count": len(flights) * (1 + mission.members),
                  "forecast": forecast.source, "skipped": skipped, "flights": flights})


def _csv_zip(result: Result) -> bytes:
    packed = io.BytesIO()
    with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(packed, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in export.write_all(result, folder):
            archive.write(path, path.name)
        archive.writestr("mission.toml", to_toml(result.mission))
    return packed.getvalue()


EXPORTS = {
    "csv": (_csv_zip, "zip", "application/zip"),
    "kml": (export.kml, "kml", "application/vnd.google-earth.kml+xml"),
    "geojson": (lambda r: json.dumps(_plain(export.geojson(r))), "geojson", "application/geo+json"),
    "toml": (lambda r: to_toml(r.mission), "toml", "application/toml"),
}


@app.get("/api/results/{key}/{kind}")
def export_result(key: str, kind: str):
    result = LIVE.result() if key == "live" else RESULTS.get(key)
    if result is None or kind not in EXPORTS:
        return _json({"detail": "This result is no longer kept. Run it again, then export."}, 404)
    write, suffix, media_type = EXPORTS[kind]
    launch = iso(min(b.launch for b in result.mission.balloons))
    return _attachment(write(result), f"shab_{launch[:10]}_{launch[11:13]}{launch[14:16]}Z.{suffix}", media_type)


# ----------------------------------------------------------- comparing with a flight


def _read_csv(upload: UploadFile, read):
    """``read(file)`` with pandas' own complaints turned into plain ones."""
    data = upload.file.read(MAX_UPLOAD + 1)
    if len(data) > MAX_UPLOAD:
        raise FlightDataError(f"The file is larger than {MAX_UPLOAD / 1e6:.0f} MB.")
    try:
        return read(io.BytesIO(data))
    except FlightDataError:
        raise
    except ValueError as exc:
        raise FlightDataError(f"This file could not be read as a CSV table: {exc}") from None


def _options(text: str) -> tuple[dict[str, str], float]:
    """Which column holds what, and the hours to add to the log's clock to get UTC."""
    try:
        raw = json.loads(text or "{}")
        return {str(k): str(v) for k, v in raw.get("columns", {}).items() if v}, 3600 * float(raw.get("add_hours") or 0)
    except (ValueError, AttributeError, TypeError):
        raise FlightDataError("The choice of columns could not be read.") from None


def _shifted(log: SensorLog, seconds: float) -> SensorLog:
    return SensorLog({name: (when + seconds, values) for name, (when, values) in log.readings.items()})


def _track(upload: UploadFile, options: str) -> Track:
    columns, seconds = _options(options)
    t = _read_csv(upload, lambda f: read_track(f, columns))
    return Track(t.time + seconds, t.lat, t.lon, t.alt, _shifted(t.sensors, seconds))


def _sensors(upload: UploadFile | None, options: str) -> SensorLog:
    if upload is None:
        return SensorLog()
    columns, seconds = _options(options)
    return _shifted(_read_csv(upload, lambda f: read_sensors(f, columns)), seconds)


@app.post("/api/flight/inspect")
def flight_inspect(file: UploadFile = File(), options: str = Form("")):
    """What a log holds: its columns, which ones were recognised, and where the balloon took off."""
    head = _read_csv(file, lambda f: pd.read_csv(f, nrows=3, skipinitialspace=True))
    file.file.seek(0)
    try:
        table, found = _read_csv(file, lambda f: flightdata._read(f, _options(options)[0]))
        rows = len(table)
    except FlightDataError:
        rows, found = None, {}
    file.file.seek(0)
    try:
        track = _track(file, options)
        at = int(np.argmax(track.time >= takeoff_time(track)))
        takeoff = {"time": iso(track.time[at]), "lat": track.lat[at], "lon": track.lon[at], "elevation": track.alt[:at + 1].min()}
    except FlightDataError:
        takeoff = None
    return _json({"columns": list(head.columns), "example": {c: str(head[c].iloc[0]) for c in head.columns} if len(head) else {},
                  "found": found, "rows": rows, "takeoff": takeoff})


def _chosen(mission: Mission, name: str):
    balloon = next((b for b in mission.balloons if b.name == name), None)
    if balloon is None:
        raise ParameterError(f"No balloon called '{name}' in the mission.")
    return balloon


def _form_mission(text: str) -> Mission:
    try:
        return _mission(json.loads(text))
    except json.JSONDecodeError:
        raise ParameterError("The mission could not be read.") from None


@app.post("/api/flight/compare")
def flight_compare(mission: str = Form(), balloon: str = Form(), track: UploadFile = File(), track_options: str = Form(""),
                   sensors: UploadFile | None = File(None), sensor_options: str = Form("")):
    """Model against measurement: from launch on its own, and held to the real track."""
    plan = _form_mission(mission)
    _chosen(plan, balloon)
    measured, temperatures = _track(track, track_options), _sensors(sensors, sensor_options)
    _check_size(plan.with_(members=0))
    with WORK:
        out = compare(plan, measured, temperatures, balloon, _forecast(plan.forecast_file))
    table = out.table.iloc[_thin(len(out.table), SERIES_POINTS)]
    series = {column: table[column].to_numpy(float).round(5) for column in table.columns if column != "time"}
    series["time"] = out.track.time[_thin(len(out.table), SERIES_POINTS)].round()
    return _json({
        "flight": {"name": balloon, "launch": out.flight.launch, "summary": out.flight.summary(), "series": _series(out.flight),
                   "site": [out.flight["lat"][0], out.flight["lon"][0]]},
        "measured": series, "metrics": out.metrics, "temperatures": out.temperatures,
        "takeoff": iso(out.track.time[0]),
    })


@app.post("/api/flight/fit")
def flight_fit(mission: str = Form(), balloon: str = Form(), names: str = Form(""), prior: float = Form(0.3),
               track: UploadFile = File(), track_options: str = Form(""),
               sensors: UploadFile | None = File(None), sensor_options: str = Form("")):
    """Tune the named parameters to the flight. The page decides whether to use the result."""
    plan = _form_mission(mission)
    chosen, wanted = _chosen(plan, balloon), [n for n in names.split(",") if n]
    if len(wanted) > 10:
        raise ParameterError("Tune at most 10 parameters at once.")
    if not 0.01 <= prior <= 2:
        raise ParameterError("The allowed change must be between 1 % and 200 %.")
    measured, temperatures = _track(track, track_options), _sensors(sensors, sensor_options)
    _check_size(plan.with_(members=0))
    with WORK:
        forecast = _forecast(plan.forecast_file)
        forecast.check_covers(chosen.lat, chosen.lon, chosen.launch)
        found = fit([Case(plan, chosen, measured, temperatures, forecast)], wanted, prior)
    return _json({"table": found.table(), "misfit_before": found.rms_before, "misfit_after": found.rms_after, "toml": found.toml()})


# ----------------------------------------------------------------- live tracking


@app.post("/api/live/start")
def live_start(body: dict):
    """Follow balloons over APRS, or relive the example flight, and predict again every few minutes."""
    plan = _example_mission() if body.get("source") == "replay" else _mission(body.get("mission"))
    _check_size(plan)
    with WORK:
        forecast = _forecast(plan.forecast_file)
    LIVE.start(plan, forecast, body, WORK, _example_track)
    return _json(LIVE.state(_series))


def _example_track() -> Track:
    if EXAMPLE is None:
        raise FlightDataError("The example is not installed with this copy of shab.")
    return read_track(EXAMPLE / "track.csv")


@app.post("/api/live/stop")
def live_stop():
    LIVE.stop()
    return _json(LIVE.state(_series))


@app.get("/api/live")
def live_state(seen: str = ""):
    return _json(LIVE.state(_series, seen))


@app.post("/api/live/earlier")
def live_earlier(balloon: str = Form(), track: UploadFile = File(), track_options: str = Form("")):
    """Add positions from before tracking began, for example an aprs.fi export."""
    if LIVE.tracker is None or not LIVE.tracker.running:
        raise AprsError("Start tracking first, then add the earlier track.")
    LIVE.tracker.remember(balloon, _track(track, track_options))
    return _json(LIVE.state(_series))


app.mount("/static", StaticFiles(directory=STATIC), name="static")
