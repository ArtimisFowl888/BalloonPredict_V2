"""A mission as plain data for the browser, and as TOML for the user to keep."""

from __future__ import annotations

import json

from ..config import Mission
from ..forecast import iso


def to_dict(mission: Mission) -> dict:
    """The structure ``config.from_dict`` reads, so a mission survives the trip to the browser and back."""
    return {
        "preset": mission.preset,
        "forecast": {"file": mission.forecast_file},
        "simulation": {"hours": mission.hours, "step_s": mission.step_s, "output_s": mission.output_s},
        "parameters": dict(mission.parameters),
        "monte_carlo": {
            "members": mission.members, "seed": mission.seed,
            "spread": {name: {"half": s.half} if s.half else {"std": s.std} for name, s in mission.spread.items()},
        },
        "balloon": [{"name": b.name, "launch": iso(b.launch), "lat": b.lat, "lon": b.lon, "elevation": b.elevation,
                     **b.overrides} for b in mission.balloons],
    }


def to_toml(mission: Mission) -> str:
    """A mission file that ``shab run`` and the dashboard read back to the same mission."""
    raw = to_dict(mission)
    spread = raw["monte_carlo"].pop("spread")
    lines = ["# Written by the shab dashboard.", f"preset = {_value(raw['preset'])}", ""]
    for table in ("forecast", "simulation", "parameters", "monte_carlo"):
        lines += [f"[{table}]", *_entries(raw[table]), ""]
    lines += ["[monte_carlo.spread]", *(f"{name} = {{ {_entries(s)[0]} }}" for name, s in spread.items()), ""]
    for balloon in raw["balloon"]:
        lines += ["[[balloon]]", *_entries(balloon), ""]
    return "\n".join(lines)


def _entries(table: dict) -> list[str]:
    return [f"{key} = {_value(value)}" for key, value in table.items()]


def _value(value) -> str:
    # TOML strings follow the JSON rules, apart from one control character.
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f") if isinstance(value, str) else f"{value!r}"
