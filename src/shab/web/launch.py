"""Start the dashboard for someone who double-clicked it: find a free port and open the browser."""

from __future__ import annotations

import socket
import webbrowser

import requests
import uvicorn

PORTS_TO_TRY = 20


def _is_dashboard(url: str) -> bool:
    """Whether a dashboard already answers there, and not some other program."""
    try:
        with requests.Session() as session:
            session.trust_env = False  # a proxy must not be asked for this computer
            return set(session.get(f"{url}/api/status", timeout=2).json()) == {"ready", "error"}
    except (requests.RequestException, ValueError, TypeError):
        return False


def _is_free(host: str, port: int) -> bool:
    try:
        socket.create_server((host, port)).close()
        return True
    except OSError:
        return False


class _Server(uvicorn.Server):
    """Opens the browser once the page can be loaded."""

    async def startup(self, sockets=None):
        await super().startup(sockets)
        url = f"http://{self.config.host}:{self.config.port}"
        print(f"The dashboard runs at {url}\n\nKeep this window open while you use it. Close it to stop.", flush=True)
        webbrowser.open(url)


def serve(host: str, port: int):
    for candidate in range(port, port + PORTS_TO_TRY):
        url = f"http://{host}:{candidate}"
        if _is_free(host, candidate):
            print("Starting the dashboard ...", flush=True)
            return _Server(uvicorn.Config("shab.web.app:app", host=host, port=candidate, log_level="warning")).run()
        if _is_dashboard(url):
            print(f"The dashboard already runs at {url}")
            return webbrowser.open(url)
    raise OSError(f"The ports {port} to {candidate} are all in use by other programs. Choose another one with --port.")
