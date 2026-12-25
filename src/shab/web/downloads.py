"""The forecast download, run in the background so that the page can show how far it is."""

from __future__ import annotations

import threading
from dataclasses import asdict, dataclass
from pathlib import Path

from ..forecast import ForecastError


class _Stopped(Exception):
    """The user pressed stop."""


@dataclass
class Job:
    state: str = "idle"  # idle, running, done, failed or stopped
    done: int = 0
    total: int = 0
    message: str = ""
    file: str = ""
    stopping: bool = False


class Downloads:
    """One download at a time: NOAA blocks clients that ask for more."""

    def __init__(self):
        self.job = Job()

    def status(self) -> dict:
        return asdict(self.job)

    def start(self, folder: Path, **request):
        if self.job.state == "running":
            raise ForecastError("A download is already running. Wait for it, or stop it first.")
        self.job = Job(state="running", message="Starting")
        threading.Thread(target=self._run, args=(self.job, folder, request), daemon=True).start()

    def stop(self):
        self.job.stopping = self.job.state == "running"

    def _run(self, job: Job, folder: Path, request: dict):
        def progress(done: int, total: int, message: str):
            if job.stopping:
                raise _Stopped
            job.done, job.total, job.message = done, total, message

        try:
            from ..download import download_gfs

            path = download_gfs(out=folder, progress=progress, **request)
            job.file, job.message, job.state = f"{folder.name}/{path.name}", f"Saved {path.name}", "done"
        except _Stopped:
            job.message, job.state = "Stopped. Nothing was saved.", "stopped"
        except Exception as exc:  # whatever went wrong, the page must hear of it
            job.message, job.state = str(exc) or type(exc).__name__, "failed"
