"""Follow balloons in the air: listen, and predict again every few minutes.

The dashboard and ``shab track`` both use ``Tracker``. It works on one thread of its own, so
that nobody waits for it, and gives out what it knows as ``Followed`` records.
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections.abc import Callable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace

import numpy as np

from .aprs import AprsError, Fix, Recorded, callsign
from .config import Mission
from .flightdata import FlightDataError, SensorLog, Track, takeoff_time
from .forecast import Forecast, ForecastError
from .live import DOWN, WAITING, Update, predict
from .params import ParameterError
from .simulate import Result, run

EVERY_S = 180.0          # a new prediction this often
LISTEN_S = 1.0           # how long one look at the source may take
REPLAY_LEAD_S = 600.0    # a replay begins this long before take-off
log = logging.getLogger("shab.tracker")


@dataclass
class Followed:
    """One balloon that is being tracked."""

    name: str
    call: str
    fixes: dict[float, Fix] = field(default_factory=dict)  # by time, so that a repeated report counts once
    plan: Result | None = None      # what was expected before launch
    update: Update | None = None    # the newest prediction
    history: list[dict] = field(default_factory=list)  # where and when each prediction put the landing
    error: str = ""                 # why the newest prediction failed
    without_height: int = 0         # reports that could not be used
    predicted: float = -math.inf    # time of the newest prediction, on the tracker's clock
    fresh: bool = True              # something was heard since then

    def track(self) -> Track:
        fixes = [self.fixes[t] for t in sorted(self.fixes)]
        columns = np.array([(f.time, f.lat, f.lon, f.alt) for f in fixes], float).reshape(-1, 4)
        return Track(*columns.T, SensorLog())


class Tracker:
    """Listens to ``source`` and keeps a prediction for every balloon in ``calls`` (balloon name: callsign)."""

    def __init__(self, mission: Mission, calls: dict[str, str], source, forecast: Forecast, every: float = EVERY_S,
                 clock: Callable[[], float] = time.time, lock=None, onupdate: Callable[[Followed], None] | None = None):
        names = {b.name for b in mission.balloons}
        for name in calls:
            if name not in names:
                raise ParameterError(f"No balloon called '{name}' in the mission.")
        self.balloons = {name: Followed(name, callsign(call)) for name, call in calls.items()}
        if not self.balloons:
            raise AprsError("Give the callsign of at least one balloon.")
        if len({b.call for b in self.balloons.values()}) < len(self.balloons):
            raise AprsError("Two balloons have the same callsign. Each tracker needs its own number, such as N0CALL-7 and N0CALL-8.")
        self.mission, self.source, self.forecast = mission, source, forecast
        self.every, self.clock, self.onupdate = every, clock, onupdate
        self.version = 0          # goes up whenever there is something new to show
        self.lock = threading.RLock()  # hold while reading the balloons
        self._work = lock or nullcontext()  # hold while computing
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---------------------------------------------------------------- what goes in

    def hear(self, fix: Fix):
        """Take in one report."""
        with self.lock:
            for b in self.balloons.values():
                if b.call != fix.call or fix.time in b.fixes:
                    continue
                if math.isfinite(fix.alt):
                    b.fixes[fix.time] = fix
                    b.fresh = True
                else:
                    b.without_height += 1
                self.version += 1

    def remember(self, name: str, track: Track):
        """Add an earlier part of the flight, for example an aprs.fi export, so that the climb counts too."""
        if name not in self.balloons:
            raise ParameterError(f"No balloon called '{name}' is being tracked.")
        now = self.clock()
        if track.time[-1] > now + 60:
            raise FlightDataError("This track ends in the future. Check the clock in the file; times must be in UTC.")
        for t, lat, lon, alt in zip(track.time, track.lat, track.lon, track.alt):
            self.hear(Fix(self.balloons[name].call, float(t), float(lat), float(lon), float(alt)))
        with self.lock:
            self.balloons[name].predicted = -math.inf  # do not wait for the next turn

    def take_over(self, other: "Tracker"):
        """Keep what an earlier tracker heard from the same callsigns, for example after changing the forecast."""
        with other.lock:
            for old in other.balloons.values():
                for b in self.balloons.values():
                    if b.call == old.call:
                        b.fixes = dict(old.fixes)

    # ---------------------------------------------------------------- the work

    def start(self):
        self._thread = threading.Thread(target=self.run, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread and self._thread is not threading.current_thread():
            self._thread.join(timeout=30)

    @property
    def running(self) -> bool:
        return not self._stop.is_set()

    @property
    def problem(self) -> str:
        return self.source.problem

    def run(self):
        """Listen and predict until ``stop`` is called, or a replay has come to its end."""
        told = ""
        try:
            while self.running:
                self.predict_due()
                for fix in self.source.poll(LISTEN_S):
                    self.hear(fix)
                if self.problem != told:
                    told = self.problem
                    if told:
                        log.warning(told)
                    self.version += 1
                if isinstance(self.source, Recorded) and self.source.finished:
                    self.predict_due(everything=True)
                    break
        except Exception:
            log.exception("Tracking stopped")
            self.source.problem = "Tracking stopped because of an error in the program. The terminal has the details."
        finally:
            self._stop.set()
            self.source.close()
            self.version += 1

    def predict_due(self, everything: bool = False):
        for b in self.balloons.values():
            if not self.running:
                return
            with self.lock:
                due = b.fresh and (everything or self.clock() - b.predicted >= self.every)
                track = b.track()
                b.fresh, b.predicted = (False, self.clock()) if due else (b.fresh, b.predicted)
            if due:
                self._predict(b, track)

    def _predict(self, b: Followed, track: Track):
        update, error = None, ""
        try:
            with self._work:
                update = predict(self.mission, b.name, track, self.forecast)
                plan = self._plan(b, update)
        except (ForecastError, FlightDataError, ParameterError) as exc:
            error = str(exc)
        with self.lock:
            b.error = error
            if update:
                b.update, b.plan = update, plan
                if update.phase != WAITING:
                    b.history.append(_landing(update))
            self.version += 1
        if self.onupdate:
            self.onupdate(b)

    def _plan(self, b: Followed, update: Update) -> Result:
        """What the forecast alone would have said, to compare with, from the real launch once that is known."""
        if update.phase == WAITING:
            return update.result
        if b.plan and abs(b.plan.nominal[b.name].launch - update.launch) < 60:
            return b.plan
        balloon = next(x for x in self.mission.balloons if x.name == b.name)
        return run(self.mission.with_(balloons=[replace(balloon, launch=update.launch)]), self.forecast)


def _landing(update: Update) -> dict:
    """Where one prediction put the landing, for showing how it moved."""
    out = {"at": update.last["time"], "phase": update.phase, "lat": None, "lon": None, "time": None}
    landing = update.result.nominal[update.balloon].landing if update.result else None
    if landing:
        out |= {k: landing[k] for k in ("lat", "lon", "time")}
    elif update.phase == DOWN:
        out |= {k: update.last[k] for k in ("lat", "lon", "time")}
    return out


def merged(balloons: list[Followed]) -> Result | None:
    """The newest predictions of all balloons as one result, for the exports."""
    results = [b.update.result for b in balloons if b.update and b.update.result]
    if not results:
        return None
    mission = results[0].mission.with_(balloons=[r.mission.balloons[0] for r in results])
    return Result(mission, results[0].forecast, {k: v for r in results for k, v in r.nominal.items()},
                  {k: v for r in results for k, v in r.members.items()})


def replay(mission: Mission, tracks: dict[str, Track], forecast: Forecast, speed: float, **options) -> Tracker:
    """A tracker that relives recorded flights ``speed`` times faster than they happened."""
    begin = min(takeoff_time(t) for t in tracks.values()) - REPLAY_LEAD_S
    started = time.monotonic()

    def clock():
        return begin + speed * (time.monotonic() - started)

    calls = {name: f"REPLAY-{i + 1}" for i, name in enumerate(tracks)}
    source = Recorded({calls[name]: track.between(begin, math.inf) for name, track in tracks.items()}, clock)
    return Tracker(mission, calls, source, forecast, clock=clock, **options)
