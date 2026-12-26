"""Write results as CSV, GeoJSON, KML (Google Earth, chase-car apps) and a JSON summary."""

from __future__ import annotations

import json
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd

from .forecast import iso
from .simulate import Result

# KML colours are aabbggrr.
_KML_COLORS = ("ff4b19e6", "ffd8a032", "ff4bb43c", "ff31a3f5", "ffb41e91", "fff0f046", "ffe632f0", "ff25a0a0")


def summary(result: Result) -> dict:
    balloons = {}
    for name, flight in result.nominal.items():
        area = result.landing_area(name)
        balloons[name] = {**flight.summary(), "landing_area": {k: v for k, v in area.items() if k != "points"}}
    return {"forecast": result.forecast.describe(), "balloons": balloons}


def geojson(result: Result) -> dict:
    features = []

    def add(shape, coordinates, **properties):
        features.append({"type": "Feature", "geometry": {"type": shape, "coordinates": coordinates}, "properties": properties})

    for name, f in result.nominal.items():
        path = [[round(x, 5), round(y, 5), round(z)] for x, y, z in zip(f["lon"], f["lat"], f["alt"])]
        add("LineString", path, balloon=name, kind="track", launch=iso(f.launch))
        if f.landing:
            add("Point", [f.landing["lon"], f.landing["lat"]], balloon=name, kind="landing", time=iso(f.landing["time"]))
        area = result.landing_area(name)
        for percent, outline in area["ellipses"].items():
            add("Polygon", [[[lon, lat] for lat, lon in outline]], balloon=name, kind=f"{percent}% landing area")
    return {"type": "FeatureCollection", "features": features}


def kml(result: Result) -> str:
    parts = ['<?xml version="1.0" encoding="UTF-8"?>', '<kml xmlns="http://www.opengis.net/kml/2.2"><Document><name>SHAB prediction</name>']
    for i, (name, f) in enumerate(result.nominal.items()):
        color, label = _KML_COLORS[i % len(_KML_COLORS)], escape(name)
        style = f"<Style><LineStyle><color>{color}</color><width>3</width></LineStyle><PolyStyle><color>30{color[2:]}</color></PolyStyle></Style>"
        path = " ".join(f"{x:.5f},{y:.5f},{z:.0f}" for x, y, z in zip(f["lon"], f["lat"], f["alt"]))
        parts.append(f"<Folder><name>{label}</name><Placemark><name>{label} track</name>{style}<LineString>"
                     f"<altitudeMode>absolute</altitudeMode><coordinates>{path}</coordinates></LineString></Placemark>")
        if f.landing:
            parts.append(f"<Placemark><name>{label} landing {iso(f.landing['time'])}</name><Point><coordinates>"
                         f"{f.landing['lon']:.5f},{f.landing['lat']:.5f}</coordinates></Point></Placemark>")
        for percent, outline in result.landing_area(name)["ellipses"].items():
            ring = " ".join(f"{lon:.5f},{lat:.5f}" for lat, lon in outline)
            parts.append(f"<Placemark><name>{label} {percent}% landing area</name>{style}<Polygon><outerBoundaryIs><LinearRing>"
                         f"<coordinates>{ring}</coordinates></LinearRing></outerBoundaryIs></Polygon></Placemark>")
        parts.append("</Folder>")
    return "".join(parts) + "</Document></kml>"


def landings(result: Result) -> pd.DataFrame:
    """One line per Monte Carlo member: where it came down, or how it ended."""
    rows = []
    for name, flights in result.members.items():
        for i, f in enumerate(flights):
            down = f.landing or {}
            rows.append({"balloon": name, "member": i + 1, "status": f.summary()["status"],
                         "time": iso(down["time"]) if down else None, "lat": down.get("lat"), "lon": down.get("lon"),
                         "max_altitude_m": f.top})
    return pd.DataFrame(rows)


def _file_names(names) -> dict[str, str]:
    """A safe file name for each balloon. No two are the same, also where upper and lower case are."""
    out, used = {}, {"landings"}
    for name in names:
        safe = "".join(c if c.isalnum() or c in "-_=." else "_" for c in name)
        unique, n = safe, 1
        while unique.casefold() in used:
            n += 1
            unique = f"{safe}_{n}"
        used.add(unique.casefold())
        out[name] = unique
    return out


def write_all(result: Result, folder) -> list[Path]:
    """Save everything about a run into ``folder``."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    written = []

    def text(name: str, content: str):
        (folder / name).write_text(content, encoding="utf-8")
        written.append(folder / name)

    names = _file_names(result.nominal)
    for name, flight in result.nominal.items():
        text(f"{names[name]}.csv", flight.table().to_csv(index=False, float_format="%.5f", lineterminator="\n"))
    if any(result.members.values()):
        text("landings.csv", landings(result).to_csv(index=False, lineterminator="\n"))
    text("summary.json", json.dumps(summary(result), indent=2))
    text("flights.geojson", json.dumps(geojson(result)))
    text("flights.kml", kml(result))
    return written
