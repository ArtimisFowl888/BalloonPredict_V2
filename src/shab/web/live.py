"""Live tracking for the page: start it, stop it, and describe what it knows."""

from __future__ import annotations

from collections.abc import Callable

import numpy as np

from ..aprs import AprsError, AprsFi, AprsIs
from ..config import Mission
from ..flightdata import Track
from ..forecast import Forecast
from ..tracker import Followed, Tracker, merged, replay

SOURCES = ("aprs-is", "aprs.fi", "replay")
EVERY_MINUTES = (1, 60)
SPEEDS = (1, 600)
TRACK_POINTS = 1500


class Live:
    """The one tracker this server runs."""

    def __init__(self):
        self.tracker: Tracker | None = None
        self.run = 0  # which start this is, so that a page knows when to forget what it had

    def start(self, mission: Mission, forecast: Forecast, body: dict, lock, recorded: Callable[[], Track]):
        source, before = body.get("source"), self.tracker
        try:
            every, speed = float(body.get("every_min", 3)), float(body.get("speed", 60))
            calls = {str(name): str(call) for name, call in dict(body.get("calls") or {}).items() if call}
        except (TypeError, ValueError):
            raise AprsError("The tracking request could not be read.") from None
        if source not in SOURCES:
            raise AprsError(f"Choose where the positions come from: {', '.join(SOURCES)}.")
        if not (EVERY_MINUTES[0] <= every <= EVERY_MINUTES[1] and SPEEDS[0] <= speed <= SPEEDS[1]):
            raise AprsError("Predict every 1 to 60 minutes, and replay 1 to 600 times faster than real.")
        if source == "replay":
            tracker = replay(mission, {mission.balloons[0].name: recorded()}, forecast, speed, every=60 * every, lock=lock)
        else:
            heard = list(calls.values())
            tracker = Tracker(mission, calls, AprsIs(heard, str(body.get("login") or "")) if source == "aprs-is"
                              else AprsFi(heard, body.get("key") or ""), forecast, every=60 * every, lock=lock)
            if before and before.source.name != "replay":
                tracker.take_over(before)
        if before:
            before.stop()
        self.tracker, self.run = tracker, self.run + 1
        tracker.start()

    def stop(self):
        if self.tracker:
            self.tracker.stop()

    def state(self, series, seen: str = "") -> dict:
        """Everything the page shows; only the version if ``seen`` is still the newest."""
        t = self.tracker
        if t is None:
            return {"version": "", "running": False, "balloons": []}
        with t.lock:
            version = f"{self.run}.{t.version}"
            out = {"version": version, "running": t.running, "now": t.clock(), "problem": t.problem, "source": t.source.name}
            if seen == version:
                return out
            return out | {"every_min": t.every / 60, "forecast": t.forecast.source,
                          "balloons": [_describe(b, series) for b in t.balloons.values()]}

    def result(self):
        if self.tracker is None:
            return None
        with self.tracker.lock:
            return merged(list(self.tracker.balloons.values()))


def _describe(b: Followed, series) -> dict:
    out = {"name": b.name, "call": b.call, "error": b.error, "without_height": b.without_height, "history": b.history,
           "phase": None, "plan": None, "next": None}
    track = b.track()
    if len(track.time):  # the newest report, also when it came after the newest prediction
        out["last"] = {"time": track.time[-1], "lat": track.lat[-1], "lon": track.lon[-1], "alt": track.alt[-1]}
    u = b.update
    if u is None:
        return out
    pick = np.unique(np.linspace(0, len(u.track.time) - 1, min(len(u.track.time), TRACK_POINTS)).astype(int)) if len(u.track.time) else []
    out |= {"phase": u.phase, "launch": u.launch, "climb": u.climb, "drift": u.drift, "wind_error": u.wind_error, "mismatch": u.mismatch,
            "track": {k: getattr(u.track, k)[pick] for k in ("time", "lat", "lon", "alt")}}
    if b.plan:
        flight = b.plan.nominal[b.name]
        out["plan"] = {"landing": flight.landing, "series": series(flight)}
    if u.result:
        flight = u.result.nominal[b.name]
        area = u.result.landing_area(b.name)
        out["next"] = {"summary": flight.summary(), "landing": flight.landing, "area": area, "series": series(flight)}
    return out
