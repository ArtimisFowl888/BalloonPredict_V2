"""Command line: ``shab run``, ``track``, ``download``, ``compare``, ``fit``, ``params``, ``serve``."""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

import pandas as pd

from . import config, export, params
from .aprs import AprsError, AprsFi, AprsIs
from .flightdata import FlightDataError, SensorLog, read_sensors, read_track
from .forecast import ForecastError, iso
from .simulate import load_forecast, run


def _pairs(items: list[str] | None) -> dict[str, str]:
    out = {}
    for item in items or []:
        key, sep, value = item.partition("=")
        if not sep:
            raise params.ParameterError(f"Write '{item}' as NAME=VALUE.")
        out[key.strip()] = value.strip()
    return out


def _mission(args) -> config.Mission:
    mission = config.load(args.mission)
    if getattr(args, "forecast", None):
        mission.forecast_file = args.forecast
    changes = {name: params.number(value, name) for name, value in _pairs(args.set).items()}
    return mission.with_(parameters={**mission.parameters, **changes})


def _show(table: pd.DataFrame):
    print(table.to_string(index=False, float_format=lambda x: f"{x:.2f}", na_rep="-"))


def cmd_run(args):
    mission = _mission(args)
    if args.days:
        mission = config.outlook(mission, args.days)
    if args.sweep:
        name, values = next(iter(_pairs([args.sweep]).items()))
        mission = config.sweep(mission, name, [params.number(v, name) for v in values.split(",")])
    forecast = load_forecast(mission.forecast_file)
    begin = time.perf_counter()
    result = run(mission, forecast, args.members)
    elapsed = time.perf_counter() - begin
    rows = []
    for name, f in result.nominal.items():
        s, area = f.summary(), result.landing_area(name)
        down = s["landing"]
        rows.append({
            "balloon": name, "launch (UTC)": iso(f.launch)[5:16], "climb m/s": s["ascent_rate"],
            "float km": s["float_alt"] and s["float_alt"] / 1000, "internal C": s["float_T_internal_C"],
            "surface C": s["float_T_surface_C"], "descent": (s["descent_start"] or "-")[11:16],
            "landing (UTC)": down["time"][5:16] if down else s["status"], "lat": down and down["lat"], "lon": down and down["lon"],
            "landed": f"{area['landed']}/{area['members']}" if area["members"] else "-",
        })
    _show(pd.DataFrame(rows))
    count = len(result.nominal) + sum(map(len, result.members.values()))
    for name in result.members:
        area = result.landing_area(name)
        if area["landed"] < 0.95 * area["members"]:
            print(f"\n{name}: only {area['landed']} of {area['members']} simulated flights landed, so its landing area is incomplete. "
                  + ", ".join(f"{n} {text}" for text, n in area["status"].items() if text != "landed") + ".")
    print(f"\n{count} flights in {elapsed:.1f} s. Forecast: {forecast.source}")
    if args.out:
        for path in export.write_all(result, args.out):
            print("wrote", path)


def cmd_track(args):
    from .tracker import Tracker, merged, replay

    mission = _mission(args)
    if args.members is not None:
        mission.members = args.members
    forecast = load_forecast(mission.forecast_file)

    def tell(b):
        if args.out and (result := merged(list(tracker.balloons.values()))):
            export.write_all(result, args.out)
        u = b.update
        if b.error or u is None:
            return print(f"{b.name}: {b.error}", flush=True)
        text = f"{iso(u.last['time'])[11:16]}Z {b.name} {u.phase} at {u.last['alt'] / 1000:.1f} km" if len(u.track.time) else f"{b.name} not heard yet"
        down = u.result and u.result.nominal[b.name].landing
        if down:
            size = u.result.landing_area(b.name)["landed"]
            text += f", lands {iso(down['time'])[5:16]}Z at {down['lat']:.4f}, {down['lon']:.4f} ({size} of {mission.members} simulated flights landed)"
        print(text, flush=True)

    options = {"every": 60 * args.every, "onupdate": tell}
    first = mission.balloons[0].name
    earlier = {name: read_track(path) for name, path in _pairs(args.earlier).items()}
    if args.replay:
        tracker = replay(mission, {first: read_track(args.replay)}, forecast, args.speed, **options)
    else:
        if not args.call:
            raise AprsError("Say which tracker to follow, such as --call N0CALL-7, or give a recorded track with --replay.")
        calls = _pairs([c if "=" in c else f"{first}={c}" for c in args.call])
        key = args.key or os.environ.get("SHAB_APRSFI_KEY", "")
        source = AprsFi(list(calls.values()), key) if args.source == "aprs.fi" else AprsIs(list(calls.values()), args.login or "")
        tracker = Tracker(mission, calls, source, forecast, **options)
    for name, track in earlier.items():
        tracker.remember(name, track)
    print("Press Ctrl + C to stop.")
    try:
        tracker.run()
    except KeyboardInterrupt:
        print("Stopped.")
    if tracker.problem:
        print(tracker.problem)


def cmd_download(args):
    from .download import download_gfs

    if args.mission:
        mission = config.load(args.mission)
        b = mission.balloons[0]
        lat, lon, start = b.lat, b.lon, min(x.launch for x in mission.balloons)
        hours = args.hours or (max(x.launch for x in mission.balloons) - start) / 3600 + mission.hours
        out = args.out or mission.forecast_file or None
    elif None in (args.lat, args.lon, args.start):
        raise ForecastError("Give a mission file, or --lat, --lon and --start.")
    else:
        lat, lon, start, hours, out = args.lat, args.lon, args.start, args.hours or 24, args.out

    def progress(done, total, message):
        print(f"\r[{done}/{total}] {message:<90.90}", end="", file=sys.stderr, flush=True)

    path = download_gfs(lat, lon, start, hours, half_width=args.half_width, cycle=args.cycle, source=args.source,
                        out=out, progress=progress)
    print(f"\nwrote {path}")


def _measured(args):
    columns = _pairs(args.column)
    if not args.sensors:
        return read_track(args.track, columns), SensorLog()
    positions = {k: v for k, v in columns.items() if not k.startswith("T_")}
    temperatures = {k: v for k, v in columns.items() if k.startswith("T_")}
    return read_track(args.track, positions), read_sensors(args.sensors, temperatures)


def cmd_compare(args):
    from .compare import compare

    mission = _mission(args)
    track, sensors = _measured(args)
    result = compare(mission, track, sensors, args.balloon)
    _show(result.metrics)
    print()
    if len(result.temperatures):
        print("Temperatures along the measured track, model minus measured:")
        _show(result.temperatures)
    else:
        print("The log has no internal or surface temperatures to compare. Use --column T_internal=NAME to point at one.")
    if args.out:
        result.table.to_csv(args.out, index=False, float_format="%.5f")
        print("wrote", args.out)


def cmd_fit(args):
    from .compare import Case, fit

    mission = _mission(args)
    track, sensors = _measured(args)
    balloon = next((b for b in mission.balloons if args.balloon in (None, b.name)), None)
    if balloon is None:
        raise params.ParameterError(f"No balloon called '{args.balloon}' in the mission.")
    result = fit([Case(mission, balloon, track, sensors, load_forecast(mission.forecast_file))], args.parameters.split(","), args.prior)
    print(result.table().to_string(index=False, float_format=lambda x: f"{x:.4g}"))
    print(f"\nMisfit {result.rms_before:.2f} -> {result.rms_after:.2f} (1 = within 500 m and 3 C)\n\n{result.toml()}")
    if args.out:
        Path(args.out).write_text(result.toml(), encoding="utf-8")
        print("wrote", args.out)


def cmd_params(args):
    group = None
    for s in params.SPECS:
        if s.group == "launch":
            continue
        if s.group != group:
            group = s.group
            print(f"\n[{group}]")
        print(f"  {s.name:<24}{s.default:>10g} {s.unit:<7} {s.help}")


def cmd_serve(args):
    try:
        import uvicorn
    except ImportError:
        raise SystemExit('The dashboard needs extra packages: pip install -e ".[web]"') from None
    from .web import launch

    if not args.open:
        print(f"Dashboard: http://{args.host}:{args.port}")
        return uvicorn.run("shab.web.app:app", host=args.host, port=args.port, log_level="warning")
    launch.serve(args.host, args.port)


def parser() -> argparse.ArgumentParser:
    top = argparse.ArgumentParser(prog="shab", description="Solar balloon trajectory, temperature and landing prediction")
    commands = top.add_subparsers(dest="command", required=True)

    def add(name, function, text):
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(function=function)
        return p

    def with_mission(p):
        p.add_argument("mission", help="mission file (TOML)")
        p.add_argument("--forecast", help="use this forecast file instead of the one in the mission")
        p.add_argument("--set", action="append", metavar="NAME=VALUE", help="override a parameter (repeatable)")

    p = add("run", cmd_run, "Predict every balloon in a mission")
    with_mission(p)
    p.add_argument("--members", type=int, help="Monte Carlo flights per balloon (0 = only the planned flight)")
    p.add_argument("--days", type=int, help="repeat the launches on this many consecutive days")
    p.add_argument("--sweep", metavar="NAME=V1,V2,...", help="fly every balloon once per value of a parameter")
    p.add_argument("--out", help="folder for CSV, KML, GeoJSON and summary files")

    p = add("track", cmd_track, "Follow balloons over APRS and predict the landing again every few minutes")
    with_mission(p)
    p.add_argument("--call", action="append", metavar="BALLOON=CALLSIGN", help="tracker of a balloon, such as N0CALL-7 (repeatable)")
    p.add_argument("--source", choices=("aprs-is", "aprs.fi"), default="aprs-is", help="where positions come from (default: %(default)s)")
    p.add_argument("--key", help="aprs.fi API key (or set SHAB_APRSFI_KEY)")
    p.add_argument("--login", help="your own callsign, to name the APRS-IS connection")
    p.add_argument("--every", type=float, default=3.0, help="minutes between predictions (default 3)")
    p.add_argument("--earlier", action="append", metavar="BALLOON=FILE", help="track from before now, such as an aprs.fi export (repeatable)")
    p.add_argument("--members", type=int, help="Monte Carlo flights per balloon")
    p.add_argument("--replay", metavar="FILE", help="relive this recorded track instead of listening")
    p.add_argument("--speed", type=float, default=60.0, help="how much faster than real a replay runs (default 60)")
    p.add_argument("--out", help="folder where the newest prediction is kept as CSV, KML, GeoJSON and a summary")

    p = add("download", cmd_download, "Fetch the GFS forecast for a mission or a place and time")
    p.add_argument("mission", nargs="?", help="mission file; sets place, time and file name")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    p.add_argument("--start", help="for example 2026-06-21T14:00Z")
    p.add_argument("--hours", type=float, help="length of the window")
    p.add_argument("--half-width", type=float, default=12.0, help="degrees around the launch site (default 12)")
    p.add_argument("--cycle", help="GFS run to use, for example 2026-06-21T06:00Z (default: newest)")
    p.add_argument("--source", choices=("auto", "nomads", "aws"), default="auto")
    p.add_argument("--out", help="file or folder to write")

    for name, function, text in (("compare", cmd_compare, "Compare a prediction with a flown track and measured temperatures"),
                                 ("fit", cmd_fit, "Tune parameters to a flown track and measured temperatures")):
        p = add(name, function, text)
        with_mission(p)
        p.add_argument("track", help="GPS log (CSV; aprs.fi exports work as they are)")
        p.add_argument("--sensors", help="temperature log, if it is a separate CSV")
        p.add_argument("--column", action="append", metavar="T_internal=NAME", help="which column holds what (repeatable)")
        p.add_argument("--balloon", help="which balloon of the mission this was (default: the first)")
        p.add_argument("--out", help="file to write")
    p.add_argument("--parameters", default="absorptivity,convection_free,drag_ascent,volume_factor",
                   help="comma-separated names (default: %(default)s)")
    p.add_argument("--prior", type=float, default=0.3, help="how far values may move, as a fraction (default 0.3)")

    add("params", cmd_params, "List every tunable parameter")
    p = add("serve", cmd_serve, "Open the dashboard")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--open", action="store_true", help="also open it in the browser, and use the next free port if this one is taken")
    return top


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    try:
        args.function(args)
    except (params.ParameterError, ForecastError, FlightDataError, AprsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
