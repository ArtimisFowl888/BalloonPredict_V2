"""
Shared progress tracker for the EarthSHAB backend.
Allows any background operation to publish progress that the frontend can poll via /api/progress.
"""

_state = {
    "active": False,
    "label": "",
    "current": 0,
    "total": 0,
    "detail": ""
}

def start(label: str, total: int, detail: str = ""):
    _state["active"] = True
    _state["label"] = label
    _state["current"] = 0
    _state["total"] = total
    _state["detail"] = detail

def update(current: int, detail: str = ""):
    _state["current"] = current
    if detail:
        _state["detail"] = detail

def finish():
    _state["active"] = False
    _state["current"] = _state["total"]

def get():
    return dict(_state)
