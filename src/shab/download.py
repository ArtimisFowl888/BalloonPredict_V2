"""Fetch the part of a GFS 0.25 degree forecast that a launch needs.

Two NOAA sources hold the same data:

* ``nomads`` cuts out the requested area on the server, so a time step is well under a
  megabyte. It keeps about ten days and blocks clients that ask too often.
* ``aws`` is the public archive back to 2021. It only serves whole-globe fields, close to
  100 MB per time step, so it is for past flights and for when NOMADS is down.

A download is complete or it fails: no file is written with time steps missing.
"""

from __future__ import annotations

import random
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import eccodes
import numpy as np
import requests

from .forecast import ForecastError, iso, to_epoch, write_forecast

USER_AGENT = "shab-forecast-client/3"
GRID_DEG = 0.25
LEVELS_HPA = (1000, 975, 950, 925, 900, 850, 800, 750, 700, 650, 600, 550, 500, 450, 400,
              350, 300, 250, 200, 150, 100, 70, 50, 40, 30, 20, 15, 10, 7, 5)
HOURS_OFFERED = (*range(0, 121), *range(123, 385, 3))
HOUR = 3600.0
HALF_WIDTH = 12.0            # degrees; in a winter jet stream balloons drift more than 700 km
CYCLE_SECONDS = 6 * HOUR
CYCLES_TO_TRY = 8            # two days back, in case NOAA is late or has a gap
NOMADS_KEEPS = 9 * 24 * HOUR
TRIES = 6
PROBE_TRIES = 4              # for the first small request to a server
BACKOFF_SECONDS = 2.0        # doubles with every retry, up to 30 s
TIMEOUT = (10, 60)           # connect, and longest silence while reading

# GRIB2 (category, number) of the meteorological fields we keep, by NOAA short name.
_PARAMETERS = {(3, 5): "HGT", (0, 0): "TMP", (2, 2): "UGRD", (2, 3): "VGRD"}
_ATMOS_FOLDER_SINCE = datetime(2021, 3, 22, 12, tzinfo=timezone.utc)  # GFS v16 moved the files
# The Windows build of ecCodes is not thread safe; where it is, decode in parallel.
_THREAD_SAFE = "ECCODES_THREADS" in eccodes.codes_get_features(eccodes.CODES_FEATURES_ENABLED)
_DECODER = nullcontext() if _THREAD_SAFE else threading.Lock()

Progress = Callable[[int, int, str], None]


class _NotPublished(ForecastError):
    """The server does not have this file (yet, or any more)."""


# ------------------------------------------------------------------ public API


def download_gfs(lat: float, lon: float, start, hours: float = 24, *, half_width=HALF_WIDTH, cycle=None,
                 source: str = "auto", out=None, step_hours: int | None = None,
                 workers: int | None = None, progress: Progress | None = None, session=None) -> Path:
    """Save the forecast around a launch and return the file's path.

    ``half_width`` is in degrees, or a ``(lat, lon)`` pair. ``cycle=None`` takes the newest
    cycle that is published, starts at or before ``start`` and spans the whole window.
    ``out`` is a ``.nc`` file or a folder. ``progress(done, total, message)`` is called from
    the calling thread.
    """
    progress = progress or (lambda done, total, message: None)
    begin = to_epoch(start)
    box = Box.around(lat, lon, half_width)
    plan = _plan(begin, hours, step_hours or (1 if hours <= 24 else 3), cycle)

    def fetch(src: _Source, client: _Client, run: datetime, steps: list[int]):
        return src, run, steps, _fetch_fields(src, client, run, steps, box, workers, progress)

    src, run, steps, (levels, fields, orog) = _first_working(source, plan, fetch, session, progress)
    return write_forecast(
        _output_path(out, run, steps, lat, lon), [run.timestamp() + h * HOUR for h in steps], levels,
        box.lats, box.lons, fields["HGT"], fields["TMP"], fields["UGRD"], fields["VGRD"], orog=orog,
        attrs={"source": f"GFS 0.25 deg, {_name(run)} cycle, from {src.label}", "cycle": iso(run.timestamp())},
    )


def latest_cycle(now=None, source: str = "auto", *, hours: float = 24, session=None) -> datetime:
    """Start time of the newest cycle already published far enough to cover ``hours`` from ``now``."""

    def probe(src: _Source, client: _Client, run: datetime, steps: list[int]) -> datetime:
        client.get(_file_url(src, run, steps[-1]) + ".idx", _parse_index, tries=PROBE_TRIES)
        return run

    plan = _plan(_now() if now is None else to_epoch(now), hours, 3, None)
    return _first_working(source, plan, probe, session, lambda *_: None)


# ------------------------------------------------------- what to ask for, and where


@dataclass(frozen=True)
class Box:
    """The wanted grid points, ascending; longitudes run past 180 only across the dateline."""

    lats: np.ndarray
    lons: np.ndarray

    @classmethod
    def around(cls, lat: float, lon: float, half_width) -> Box:
        dlat, dlon = (float(w) for w in np.broadcast_to(half_width, 2))
        if not (-90 <= lat <= 90 and -180 <= lon <= 360 and dlat > 0 and dlon > 0):
            raise ForecastError(f"Not a usable area: {lat}, {lon} with half width {half_width} degrees.")
        lon = (lon + 180) % 360 - 180
        west, east = (lon - dlon, lon + dlon) if dlon < 180 else (-180.0, 180.0)
        if west < -180:
            west, east = west + 360, east + 360
        return cls(_grid_points(max(lat - dlat, -90), min(lat + dlat, 90)), _grid_points(west, east))


def _grid_points(low: float, high: float) -> np.ndarray:
    return np.arange(np.floor(low / GRID_DEG), np.ceil(high / GRID_DEG) + 1) * GRID_DEG


def _now() -> float:
    return time.time()


def _name(run: datetime) -> str:
    return f"{run:%Y-%m-%d %H}Z"


def _plan(begin: float, hours: float, step: int, cycle) -> list[tuple[datetime, list[int]]]:
    """Cycles worth trying, newest first, each with the fewest forecast hours that span the window."""
    if hours <= 0 or step not in (1, 3, 6, 12):
        raise ForecastError("Ask for more than 0 hours, in steps of 1, 3, 6 or 12 hours.")
    if cycle is None:
        newest = min(begin, _now()) // CYCLE_SECONDS * CYCLE_SECONDS
        runs = [newest - i * CYCLE_SECONDS for i in range(CYCLES_TO_TRY)]
    else:
        runs = [to_epoch(cycle)]
        if runs[0] % CYCLE_SECONDS:
            raise ForecastError("GFS cycles start at 00, 06, 12 and 18 UTC. Choose one of those.")
        if runs[0] > begin:
            raise ForecastError(f"The launch at {iso(begin)} is before the chosen cycle ({iso(runs[0])}). "
                                "Choose an earlier cycle, or leave the cycle out.")
    end = begin + hours * HOUR
    offered = [h for h in HOURS_OFFERED if h % step == 0]
    plan = []
    for run in runs:
        first, last = (begin - run) / HOUR, (end - run) / HOUR
        if last <= offered[-1]:
            low, high = max(h for h in offered if h <= first), min(h for h in offered if h >= last)
            plan.append((datetime.fromtimestamp(run, timezone.utc), [h for h in offered if low <= h <= high]))
    if not plan:
        raise ForecastError(f"GFS forecasts reach 16 days ahead, which does not cover {iso(end)}. "
                            "Shorten the window, choose a later cycle, or try again closer to the launch.")
    return plan


def _first_working(source: str, plan, use: Callable, session, progress: Progress):
    """``use(source, client, run, steps)`` for the newest published cycle, on the first source that delivers."""
    recent = _now() - plan[0][0].timestamp() < NOMADS_KEEPS
    names = (["nomads", "aws"] if recent else ["aws"]) if source == "auto" else [source]
    if names[0] not in _SOURCES:
        raise ForecastError(f"Unknown forecast source '{source}'. Use auto, nomads or aws.")
    problems: list[str] = []
    for src in map(_SOURCES.get, names):
        if problems:
            progress(0, 1, f"{problems[-1]} Switching to {src.label}.")
        client = _Client(session or _new_session(), src.interval)
        try:
            for run, steps in plan:
                try:
                    return use(src, client, run, steps)
                except _NotPublished:
                    continue
            older = " or the ones just before it" if len(plan) > 1 else ""
            raise ForecastError(f"it does not have the {_name(plan[0][0])} cycle{older}. {src.keeps} New cycles appear "
                                "4 to 5 hours after their start time. Choose an earlier cycle, or try again later.")
        except ForecastError as exc:
            problems.append(f"{src.label}: {exc}")
    raise ForecastError(" ".join(problems))


def _output_path(out, run: datetime, steps: list[int], lat: float, lon: float) -> Path:
    """The name holds everything that sets one download apart, so that none overwrites another by surprise."""
    lon = (lon + 180) % 360 - 180
    place = f"{abs(lat):.2f}{'N' if lat >= 0 else 'S'}_{abs(lon):.2f}{'E' if lon >= 0 else 'W'}"
    out = Path("forecasts" if out is None else out)
    return out if out.suffix and not out.is_dir() else out / f"gfs_{run:%Y%m%d_%H}_f{steps[0]:03d}-{steps[-1]:03d}_{place}.nc"


# ------------------------------------------------------------------------ HTTP


class _Client:
    """GET with retries, never starting requests faster than one per ``interval`` seconds."""

    def __init__(self, session, interval: float):
        self.session, self.interval = session, interval
        self.cancelled = threading.Event()  # ends waits early once the download has failed
        self._lock = threading.Lock()
        self._next_start = 0.0

    def _pause(self, seconds: float):
        if self.cancelled.wait(max(seconds, 0.0)):
            raise ForecastError("the download was stopped.")

    def _wait_for_turn(self):
        with self._lock:
            now = time.monotonic()
            begin = max(now, self._next_start)
            self._next_start = begin + self.interval
        self._pause(begin - now)

    def get(self, url: str, parse: Callable[[bytes], object], byte_range: str = "", tries: int = TRIES):
        """``parse(body)`` of a good answer. ``parse`` raises ValueError on a bad one, which is retried."""
        headers = {"User-Agent": USER_AGENT, **({"Range": f"bytes={byte_range}"} if byte_range else {})}
        problem = ""
        for attempt in range(tries):
            if attempt:
                self._pause(min(BACKOFF_SECONDS * 2 ** (attempt - 1), 30.0) * random.uniform(0.75, 1.25))
            self._wait_for_turn()
            try:
                # NOMADS redirects blocked clients to a web page, so a redirect is an answer too.
                reply = self.session.get(url, headers=headers, timeout=TIMEOUT, allow_redirects=False)
            except requests.RequestException as exc:
                problem = f"the connection failed ({type(exc).__name__})"
                continue
            if reply.status_code == 404:
                raise _NotPublished(f"{urlsplit(url).netloc} does not have {url}.")
            if reply.status_code in (301, 302, 307, 403, 429):
                # Asking again would extend the block.
                raise ForecastError(f"it refused the request (HTTP {reply.status_code}), usually because too many "
                                    "came from this internet address. Wait 10 minutes before trying it again.")
            if reply.status_code not in (200, 206):
                problem = f"the server answered HTTP {reply.status_code}"
                continue
            try:
                return parse(reply.content)
            except ValueError:
                text = " ".join(re.sub(rb"<[^>]*>", b" ", reply.content[:2000]).decode("ascii", "ignore").split())
                if re.search("not (present|found|available)|does not exist", text, re.IGNORECASE):
                    raise _NotPublished(text[:200]) from None
                problem = f"the answer was not complete forecast data ({text[:80]!r})"
        raise ForecastError(f"{problem}, {tries} times in a row. Check the internet connection and try again.")


@dataclass(frozen=True)
class _Source:
    """Where the files are, and how hard the server may be asked."""

    label: str
    files: str         # folder that holds the gfs.YYYYMMDD folders
    keeps: str
    workers: int
    max_workers: int
    interval: float    # least seconds between requests
    make_jobs: Callable


def _new_session() -> requests.Session:
    session = requests.Session()
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=64))  # a connection per worker
    return session


def _folder(run: datetime) -> str:
    return f"gfs.{run:%Y%m%d/%H}" + ("/atmos" if run >= _ATMOS_FOLDER_SINCE else "")


def _file_name(run: datetime, hour: int) -> str:
    return f"gfs.t{run:%H}z.pgrb2.0p25.f{hour:03d}"


def _file_url(src: _Source, run: datetime, hour: int) -> str:
    return f"{src.files}/{_folder(run)}/{_file_name(run, hour)}"


def _nomads_url(run: datetime, hour: int, box: Box, terrain: bool) -> str:
    """GRIB filter request for one time step. Whole degrees, rounded outward, and 0..360 longitudes
    (past 360 across Greenwich), which is how NOAA documents the service."""
    script = "filter_gfs_0p25.pl" if hour % 3 == 0 else "filter_gfs_0p25_1hr.pl"
    west = int(np.floor(box.lons[0]))
    width = min(int(np.ceil(box.lons[-1])) - west, 360)
    west = west % 360 if width < 360 else 0
    query = {"file": _file_name(run, hour)}
    query |= {f"lev_{level}_mb": "on" for level in LEVELS_HPA} | ({"lev_surface": "on"} if terrain else {})
    query |= {f"var_{name}": "on" for name in _PARAMETERS.values()}
    query |= {"subregion": "", "leftlon": west, "rightlon": west + width,
              "toplat": int(np.ceil(box.lats[-1])), "bottomlat": int(np.floor(box.lats[0])),
              "dir": f"/{_folder(run)}"}
    return f"https://nomads.ncep.noaa.gov/cgi-bin/{script}?{urlencode(query)}"


def _nomads_jobs(src: _Source, client: _Client, run: datetime, steps: list[int], box: Box, workers: int):
    # The last step is published last: one small request tells whether the cycle is ready.
    client.get(_file_url(src, run, steps[-1]) + ".idx", _parse_index, tries=PROBE_TRIES)
    return [partial(client.get, _nomads_url(run, h, box, terrain=h == steps[0]), _split_messages) for h in steps], 0


def _aws_jobs(src: _Source, client: _Client, run: datetime, steps: list[int], box: Box, workers: int):
    urls = [_file_url(src, run, h) for h in steps]
    with ThreadPoolExecutor(workers) as pool:
        indexes = list(pool.map(lambda url: client.get(url + ".idx", _parse_index), urls))
    jobs, size = [], 0
    for url, index in zip(urls, indexes):
        for first, last in _byte_ranges(index, terrain=url == urls[0]):
            jobs.append(partial(client.get, url, _split_messages, byte_range=f"{first}-{last}"))
            size += last - first + 1
    return jobs, size


_SOURCES = {
    "nomads": _Source("NOAA NOMADS", "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod",
                      "It keeps about 10 days.", 2, 2, 1.0, _nomads_jobs),
    "aws": _Source("the AWS archive", "https://noaa-gfs-bdp-pds.s3.amazonaws.com",
                   "It starts in January 2021.", 16, 64, 0.0, _aws_jobs),
}


def _parse_index(body: bytes) -> list[tuple[int, str, str]]:
    """(first byte, variable, level) of every message listed in a ``.idx`` file."""
    rows = [line.split(":") for line in body.decode("ascii").splitlines() if line]
    if not rows or min(map(len, rows)) < 5:
        raise ValueError("not a GRIB index")
    return [(int(row[1]), row[3], row[4]) for row in rows]


def _byte_ranges(index, terrain: bool) -> list[tuple[int, int]]:
    """First and last byte of the wanted messages, touching ones joined to save requests.

    A message ends where the next begins; the last one in the file is never one we want.
    """
    wanted = {(name, f"{level} mb") for name in _PARAMETERS.values() for level in LEVELS_HPA}
    if terrain:
        wanted.add(("HGT", "surface"))
    ranges: list[tuple[int, int]] = []
    for (first, name, level), (following, *_) in zip(index, index[1:]):
        if (name, level) not in wanted:
            continue
        if ranges and ranges[-1][1] + 1 == first:
            first = ranges.pop()[0]
        ranges.append((first, following - 1))
    return ranges


# ------------------------------------------------------------------------ GRIB


def _split_messages(body: bytes) -> list[bytes]:
    """The GRIB2 messages in ``body``; ValueError if it is anything else or was cut short."""
    messages, at = [], 0
    while at < len(body) or not messages:
        message = body[at:at + int.from_bytes(body[at + 8:at + 16], "big")]
        if message[:4] != b"GRIB" or message[-4:] != b"7777":
            raise ValueError("not whole GRIB messages")
        messages.append(message)
        at += len(message)
    return messages


def _decode(message: bytes, box: Box):
    """(name, level, valid time, values on the box) of a wanted field, else None. Level 0 is the ground."""
    with _DECODER:
        gid = eccodes.codes_new_from_message(message)
        try:
            get = partial(eccodes.codes_get, gid)
            name = _PARAMETERS.get((get("parameterCategory"), get("parameterNumber")))
            level = {"isobaricInhPa": get("level"), "surface": 0}.get(get("typeOfLevel"))
            if name is None or level not in (0, *LEVELS_HPA) or (level == 0 and name != "HGT"):
                return None
            valid = datetime.strptime(f"{get('validityDate')}{get('validityTime'):04d}", "%Y%m%d%H%M")
            return name, level, to_epoch(valid), _crop(gid, box)
        except eccodes.CodesInternalError as exc:
            raise ForecastError(f"it sent GRIB data that cannot be read ({exc}).") from exc
        finally:
            eccodes.codes_release(gid)


def _crop(gid: int, box: Box) -> np.ndarray:
    """Values at the box's grid points, whichever way the message scans the globe."""
    get = partial(eccodes.codes_get, gid)
    ni, nj = get("Ni"), get("Nj")
    dlat = get("jDirectionIncrementInDegrees") * (1 if get("jScansPositively") else -1)
    dlon = get("iDirectionIncrementInDegrees") * (-1 if get("iScansNegatively") else 1)
    rows = np.rint((box.lats - get("latitudeOfFirstGridPointInDegrees")) / dlat).astype(int)
    around = round(360 / abs(dlon))
    columns = np.rint((box.lons - get("longitudeOfFirstGridPointInDegrees")) / dlon).astype(int) % around
    if get("numberOfMissing") or rows.min() < 0 or rows.max() >= nj or columns.max() >= ni:
        raise ForecastError("the data it sent does not cover the requested area.")
    values = eccodes.codes_get_values(gid)
    values = values.reshape(ni, nj).T if get("jPointsAreConsecutive") else values.reshape(nj, ni)
    return values[np.ix_(rows, columns)].astype(np.float32)


# -------------------------------------------------------------------- assembly


def _fetch_fields(src: _Source, client: _Client, run: datetime, steps: list[int], box: Box,
                  workers: int | None, progress: Progress):
    """(levels, {name: [time, level, lat, lon]}, terrain) for one cycle, or an error if anything is missing."""
    workers = min(workers or src.workers, src.max_workers)
    progress(0, 1, f"Looking up the {_name(run)} cycle on {src.label}")
    jobs, size = src.make_jobs(src, client, run, steps, box, workers)
    shape = (len(steps), len(LEVELS_HPA), len(box.lats), len(box.lons))
    fields = {name: np.full(shape, np.nan, np.float32) for name in _PARAMETERS.values()}
    orog, received = None, 0
    at_time = {run.timestamp() + h * HOUR: i for i, h in enumerate(steps)}

    def work(job):
        messages = job()
        return sum(map(len, messages)), [_decode(message, box) for message in messages]

    pool = ThreadPoolExecutor(workers)
    try:
        for done, future in enumerate(as_completed([pool.submit(work, job) for job in jobs]), 1):
            length, decoded = future.result()
            received += length
            for name, level, valid, values in filter(None, decoded):
                if level == 0:
                    orog = values
                elif valid in at_time:
                    fields[name][at_time[valid], LEVELS_HPA.index(level)] = values
            total = f" of {size / 1e6:.0f}" if size else ""
            progress(done, len(jobs), f"{_name(run)} from {src.label}: {received / 1e6:.1f}{total} MB")
    except BaseException:
        client.cancelled.set()
        raise
    finally:
        pool.shutdown(cancel_futures=True)
        client.cancelled.clear()  # the client goes on to an older cycle if this one was not all there
    keep = _complete_levels(fields, steps)
    if orog is None:
        raise ForecastError("the terrain height is missing from the data it sent. Try again.")
    return np.array(LEVELS_HPA)[keep], {name: a[:, keep] for name, a in fields.items()}, orog


def _complete_levels(fields: dict[str, np.ndarray], steps: list[int]) -> np.ndarray:
    """Which levels GFS provides. One that only some steps or variables have is an error."""
    have = np.stack([np.isfinite(a).all(axis=(2, 3)) for a in fields.values()])  # [variable, step, level]
    offered = have.any(axis=(0, 1))
    short = ~have[:, :, offered].all(axis=(0, 2))
    if short.any() or not offered.any():
        hours = ", ".join(f"f{h:03d}" for h, bad in zip(steps, short) if bad) or "all"
        raise ForecastError(f"data is missing for forecast hours {hours}. Nothing was saved. Try again.")
    return offered
