"""Start an unpacked portable copy the way a double click does, fly the example flight, and stop it again.

    python tools/portable/check.py "C:/some folder/shab-VERSION-windows-portable"
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

URL = "http://127.0.0.1:8000"
PATIENCE_S = 300


def ask(path: str, body: dict | None = None):
    request = urllib.request.Request(URL + path, body and json.dumps(body).encode(), {"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=PATIENCE_S) as answer:
            return json.load(answer)
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{path}: {exc.read().decode()}") from None


def wait_until_ready(program: subprocess.Popen):
    deadline = time.monotonic() + PATIENCE_S
    while time.monotonic() < deadline and program.poll() is None:
        try:
            status = ask("/api/status")
        except OSError:
            status = {"ready": False, "error": ""}
        if status["error"]:
            raise SystemExit(status["error"])
        if status["ready"]:
            return
        time.sleep(0.2)
    raise SystemExit("The dashboard did not start.")


def dashboard(folder: Path) -> float:
    """Fly the example in the dashboard. Returns how long the start took."""
    begin = time.monotonic()
    program = subprocess.Popen([str(folder / "Start dashboard.bat")])
    try:
        wait_until_ready(program)
        seconds = time.monotonic() - begin
        result = ask("/api/run", ask("/api/example"))
        area = result["flights"][0]["area"]
        assert area["members"] == 200 and area["landed"] > 190, area["status"]  # one or two may leave the small example forecast
        assert ask("/api/setup")["folder"] == str(folder / "forecasts"), "forecasts would be saved somewhere else"
        return seconds
    finally:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(program.pid)], check=True)
        program.wait()


def command_line(folder: Path):
    """The command must work from any folder."""
    mission = folder / "examples" / "shab14v" / "mission.toml"
    done = subprocess.run([str(folder / "shab.bat"), "run", str(mission)], cwd=Path.home(), capture_output=True, text=True)
    assert done.returncode == 0 and "201 flights" in done.stdout, done.stdout + done.stderr


def main():
    folder = Path(sys.argv[1]).resolve()
    print(f"First start: ready after {dashboard(folder):.0f} s", flush=True)
    print(f"Second start: ready after {dashboard(folder):.0f} s", flush=True)
    command_line(folder)
    print("The dashboard and the command line work.")


if __name__ == "__main__":
    main()
