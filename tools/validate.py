"""Score the physics against a folder of real flights.

    python tools/validate.py FLIGHTS.csv FORECASTS_DIR [--preset earthshab] [--members 200]
    python tools/validate.py FLIGHTS.csv FORECASTS_DIR --fit absorptivity,drag_ascent

FLIGHTS.csv is the 2021 OSU campaign table (one row per flight, with a ``track_file``
column relative to the table). FORECASTS_DIR holds one forecast per day, named
``YYYY-MM-DD_*.nc``; with several cycles for a day, choose with ``--cycle 00``.
Run this after changing the physics: the bias columns show at once what got better or worse.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from shab.compare import Case, distance_km, fit
from shab.config import Balloon, Mission, Spread
from shab.flightdata import SensorLog, flown_part, read_track
from shab.forecast import Forecast, to_epoch
from shab.simulate import profile, run

SPREAD = {
    "volume_factor": Spread(0.05), "absorptivity": Spread(0.03), "convection_free": Spread(0.10),
    "drag_ascent": Spread(0.30), "drag_descent": Spread(0.07), "launch_time": Spread(half=300),
}


def launch_method(row) -> dict[str, float]:
    if row.launch_method == "Ast":  # towed up by a helium balloon that bursts
        return {"tow_altitude": row.ascent_end_elev_m, "tow_speed": row.ascent_rate_mps}
    if row.launch_method == "Aug":  # helium added to the envelope; the amount was not recorded
        return {"helium_lift": 1.0}
    return {}


def load_cases(table: Path, forecasts: Path, cycle: str, preset: str, methods: str) -> list[tuple[pd.Series, Case]]:
    cases = []
    for _, row in pd.read_csv(table, dtype={"flight": str}).iterrows():
        files = sorted(forecasts.glob(f"{row.date}_{cycle}*.nc"))
        if row.launch_method not in methods.split(",") or not isinstance(row.track_file, str) or not files:
            continue
        launch = to_epoch(f"{row.date}T{row.launch_time_utc_minus5.zfill(8)}-05:00")
        balloon = Balloon(row.flight, launch, row.pad_lat, row.pad_lng, float(row.launch_elev_m), {
            "diameter": row.diameter_m_approx, "payload_mass": row.hanging_mass_kg,
            "envelope_mass": row.envelope_mass_kg_est, **launch_method(row)})
        mission = Mission([balloon], {"wind_error": 3.2, "wind_error_low": 1.8}, preset, hours=17, spread=SPREAD)
        track = read_track(table.parent / row.track_file).between(launch - 60, np.inf)
        cases.append((row, Case(mission, balloon, track, SensorLog(), Forecast.load(files[0]))))
    return cases


def score(row, case: Case, members: int) -> dict:
    result = run(case.mission, case.forecast, members)
    flight, track = result.nominal[row.flight], flown_part(case.track)
    real, model = profile(track.time, track.alt), profile(flight.time, flight["alt"])
    out = {"flight": row.flight, "method": row.launch_method, "kg": row.hanging_mass_kg}
    out["climb"], out["climb_err_%"] = real["ascent_rate"], 100 * (model["ascent_rate"] / real["ascent_rate"] - 1)
    out["float_km"], out["float_err_km"] = real["float_alt"] / 1000, (model["float_alt"] - real["float_alt"]) / 1000
    # Balloons that tore away or stopped reporting early say nothing about descent.
    if row.landing_type == "Nom" and real["descent_start"] and flight.landing:
        out["sunset_err_min"] = (model["descent_start"] - real["descent_start"]) / 60
        out["descent_err_%"] = 100 * (model["descent_rate"] / real["descent_rate"] - 1)
        out["land_err_min"] = (flight.landing["time"] - track.time[-1]) / 60
        out["land_err_km"] = distance_km(track.lat[-1], track.lon[-1], flight.landing["lat"], flight.landing["lon"])
        down = [f.landing for f in result.members[row.flight] if f.landing]
        if len(down) > 20:
            out["inside_%"] = _percentile([(d["lat"], d["lon"]) for d in down], track.lat[-1], track.lon[-1])
    return out


def _percentile(points, lat: float, lon: float) -> float:
    """Smallest landing ellipse, in percent, that contains the real landing."""
    xy = np.array(points)
    offset = np.array([lat, lon]) - xy.mean(0)
    return 100 * (1 - np.exp(-0.5 * offset @ np.linalg.solve(np.cov(xy.T), offset)))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("flights", type=Path)
    p.add_argument("forecasts", type=Path)
    p.add_argument("--preset", default="shab")
    p.add_argument("--cycle", default="12", help="forecast cycle in the file name")
    p.add_argument("--methods", default="G,Aug,Ast")
    p.add_argument("--members", type=int, default=0)
    p.add_argument("--fit", help="tune these parameters to all flights together")
    args = p.parse_args()
    cases = load_cases(args.flights, args.forecasts, args.cycle, args.preset, args.methods)
    if args.fit:
        print(fit([c for _, c in cases], args.fit.split(",")).table().to_string(index=False))
        return
    table = pd.DataFrame([score(row, case, args.members) for row, case in cases])
    print(table.to_string(index=False, float_format=lambda x: f"{x:.1f}", na_rep="-"))
    errors = table.filter(like="_err_")
    print("\n" + pd.DataFrame({"mean": errors.mean(), "std": errors.std(), "mean abs": errors.abs().mean(),
                               "median abs": errors.abs().median()}).round(2).to_string())
    if "inside_%" in table:
        inside = table["inside_%"].dropna()
        print(f"\nLandings inside the 50% area: {(inside <= 50).mean():.0%}, inside the 90% area: {(inside <= 90).mean():.0%} of {len(inside)}")


if __name__ == "__main__":
    main()
