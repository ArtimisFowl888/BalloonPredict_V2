"""Score the physics against a folder of real flights.

    python tools/validate.py FLIGHTS.csv FORECASTS_DIR [--preset earthshab] [--members 200]
    python tools/validate.py FLIGHTS.csv FORECASTS_DIR --fit absorptivity,drag_ascent
    python tools/validate.py FLIGHTS.csv FORECASTS_DIR --cycle 06 --live

FLIGHTS.csv is the 2021 OSU campaign table (one row per flight, with a ``track_file``
column relative to the table). FORECASTS_DIR holds one forecast per day, named
``YYYY-MM-DD_*.nc``; with several cycles for a day, choose with ``--cycle 00``.
Run this after changing the physics: the bias columns show at once what got better or worse.
``--live`` cuts every track off at several moments and predicts the rest, as live tracking would.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
import pandas as pd

from shab.compare import Case, distance_km, fit
from shab.config import Balloon, Mission
from shab.flightdata import SensorLog, flown_part, read_track
from shab.live import predict
from shab.forecast import Forecast, to_epoch
from shab.simulate import profile, run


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
        disputed = "DISPUTED" in str(row.mass_note)  # flight 4.2: nobody is sure how many payloads it carried
        if disputed or row.launch_method not in methods.split(",") or not isinstance(row.track_file, str) or not files:
            continue
        launch = to_epoch(f"{row.date}T{row.launch_time_utc_minus5.zfill(8)}-05:00")
        balloon = Balloon(row.flight, launch, row.pad_lat, row.pad_lng, float(row.launch_elev_m), {
            "diameter": row.diameter_m_approx, "payload_mass": row.hanging_mass_kg,
            "envelope_mass": row.envelope_mass_kg_est, **launch_method(row)})
        mission = Mission([balloon], {}, preset, hours=17)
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


def moments(track) -> dict[str, float]:
    """When to look at a flight again, and the last time it was above 85 % of its float altitude."""
    begin, high = track.time[0], profile(track.time, track.alt)["float_alt"]
    leaves = track.time[np.flatnonzero(track.alt > 0.85 * high)[-1]]
    out = {f"{h} h after take-off": begin + 3600 * h for h in (0.5, 1, 2, 4, 6, 8) if begin + 3600 * h < leaves - 1800}
    out |= {"1 h before leaving float": leaves - 3600, "leaving float": leaves}
    for share in (50, 20):
        below = np.flatnonzero(track.alt > share / 100 * high)[-1] + 1
        if below < len(track.time) - 2:
            out[f"at {share} % of float altitude"] = track.time[below]
    return out


def score_live(row, case: Case, members: int) -> list[dict]:
    """Landing errors of the forecast alone and of predictions made during the flight."""
    track, rows = flown_part(case.track), []
    if track.alt[-1] > 3900:  # lost long before it landed
        return rows
    end = track.lat[-1], track.lon[-1]
    for label, now in {"before launch": None, **moments(track)}.items():
        result = (run(case.mission, case.forecast, members) if now is None else
                  predict(case.mission, row.flight, case.track.between(-np.inf, now), case.forecast, members).result)
        landing = result.nominal[row.flight].landing if result else None
        down = [(f.landing["lat"], f.landing["lon"]) for f in result.members[row.flight] if f.landing] if result else []
        rows.append({"when": label, "flight": row.flight,
                     "km": distance_km(*end, landing["lat"], landing["lon"]) if landing else np.nan,
                     "inside_%": _percentile(down, *end) if len(down) > 20 else np.nan,
                     "radius_km": 2.146 * np.sqrt(np.std([d[0] for d in down]) * 111.2 * np.std([d[1] for d in down]) * 111.2
                                                  * np.cos(np.radians(end[0]))) if len(down) > 20 else np.nan})
    return rows


def show_live(rows: list[dict]):
    table = pd.DataFrame(rows)
    groups = table.groupby("when", sort=False)
    print(pd.DataFrame({
        "flights": groups.size(), "median km": groups["km"].median(), "mean km": groups["km"].mean(),
        "90% area radius km": groups["radius_km"].median(),
        "inside 50% area": groups["inside_%"].apply(lambda x: 100 * (x <= 50).mean()),
        "inside 90% area": groups["inside_%"].apply(lambda x: 100 * (x <= 90).mean()),
    }).round(1).to_string())


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("flights", type=Path)
    p.add_argument("forecasts", type=Path)
    p.add_argument("--preset", default="shab")
    p.add_argument("--cycle", default="12", help="forecast cycle in the file name")
    p.add_argument("--methods", default="G,Aug,Ast")
    p.add_argument("--members", type=int, default=0)
    p.add_argument("--live", action="store_true", help="score predictions made during the flight")
    p.add_argument("--fit", help="tune these parameters to all flights together")
    args = p.parse_args()
    cases = load_cases(args.flights, args.forecasts, args.cycle, args.preset, args.methods)
    if args.live:
        return show_live([r for row, case in cases for r in score_live(row, case, args.members or 200)])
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
