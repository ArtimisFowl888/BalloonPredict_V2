"""Hear where a balloon is right now, over APRS.

Every source has the same two methods: ``poll(wait)`` returns the positions that came in,
after at most ``wait`` seconds, and ``close()`` ends it.

* ``AprsIs`` listens to the APRS internet network itself. It needs nothing but the balloon's
  callsign, and hears a position within a second or two of any ground station.
* ``AprsFi`` asks the aprs.fi web site. It needs a free key from an aprs.fi account.
* ``Recorded`` plays back tracks that were flown before, as if they were happening now.

To add another kind of tracker, write one more class with these two methods.
"""

from __future__ import annotations

import math
import re
import secrets
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass

import requests

from .flightdata import Track

SERVER = ("rotate.aprs2.net", 14580)  # the port that sends only what the filter asks for
CLIENT = ("shab-live-tracker", "3.1")
SILENCE = 90.0             # seconds; servers say something every 20, so longer means the line is dead
RETRY = (5.0, 120.0)       # first and longest pause before connecting again
APRS_FI = "https://api.aprs.fi/api/get"
APRS_FI_INTERVAL = 60.0    # trackers report about once a minute, so asking more often finds nothing new
FEET = 0.3048
_REFUSAL = re.compile("not allowed|invalid|banned|denied", re.IGNORECASE)
_CALL = re.compile(r"[A-Z0-9]{3,9}(-[A-Z0-9]{1,2})?")


class AprsError(ValueError):
    """A callsign or key that cannot work, or a server that refuses."""


@dataclass(frozen=True)
class Fix:
    """One reported position."""

    call: str
    time: float   # epoch seconds
    lat: float
    lon: float
    alt: float    # metres above sea level; nan when the tracker sent none
    comment: str = ""


def callsign(text: str) -> str:
    """The callsign as APRS writes it. Refuses anything else, because it becomes part of a server command."""
    call = str(text).strip().upper()
    if not _CALL.fullmatch(call):
        raise AprsError(f"'{text}' is not an APRS callsign. Write it like N0CALL-7, with the number of the tracker.")
    return call


# ------------------------------------------------------------------- packets


def parse(line: str, received: float) -> Fix | None:
    """The position in one APRS packet (``SOURCE>TO,PATH:text``), or None if it holds none."""
    head, colon, body = line.rstrip("\r\n").partition(":")
    source, arrow, path = head.partition(">")
    if not (colon and arrow and body):
        return None
    kind, rest = body[0], body[1:]
    try:
        if kind == "}":  # a packet passed on from another network, whole
            return parse(rest, received)
        if kind in "`'":
            return Fix(source, received, *_mic_e(path.split(",")[0].split("-")[0], rest))
        if kind == ";":
            source, alive, rest = rest[:9].strip(), rest[9], rest[10:]
            kind = "@" if alive == "*" else ""
        elif kind == ")":
            end = min((i for i in map(rest.find, "!_") if i >= 3), default=-1)
            source, kind, rest = rest[:end].strip(), rest[end], rest[end + 1:]
        if kind in ("/", "@"):
            received, rest = _clock(rest[:7], received), rest[7:]
        elif kind not in ("!", "="):
            return None
        return Fix(source, received, *_position(rest))
    except (ValueError, IndexError, OverflowError):  # garbled on the air, which is ordinary
        return None


def _clock(stamp: str, received: float) -> float:
    """The time in a packet if it is precise (HHMMSSh); otherwise when it was heard."""
    if not re.fullmatch(r"\d{6}h", stamp):
        return received
    seconds = int(stamp[:2]) * 3600 + int(stamp[2:4]) * 60 + int(stamp[4:6])
    behind = (received - seconds + 43_200) % 86_400 - 43_200  # the nearest such time of day
    return received - behind if -60 <= behind < 3600 else received


def _position(text: str) -> tuple[float, float, float, str]:
    plain = re.match(r"(\d\d)(\d\d\.\d\d)([NS]).(\d{3})(\d\d\.\d\d)([EW]).", text)
    if plain:
        lat_deg, lat_min, ns, lon_deg, lon_min, ew = plain.groups()
        lat = (int(lat_deg) + float(lat_min) / 60) * (1 if ns == "N" else -1)
        lon = (int(lon_deg) + float(lon_min) / 60) * (1 if ew == "E" else -1)
        comment, alt = text[plain.end():], math.nan
    else:
        if len(text) < 13 or text[0].isdigit() or text[0] == " ":
            raise ValueError("no position")
        lat, lon = 90 - _base91(text[1:5]) / 380_926, -180 + _base91(text[5:9]) / 190_463
        comment, alt = text[13:], math.nan
        if text[10] != " " and (ord(text[12]) - 33) & 0x18 == 0x10:
            alt = 1.002 ** _base91(text[10:12]) * FEET
    return _checked(lat, lon, alt, comment)


def _base91(text: str) -> int:
    total = 0
    for c in text:
        digit = ord(c) - 33
        if not 0 <= digit < 91:
            raise ValueError("not base 91")
        total = total * 91 + digit
    return total


def _mic_e(to: str, text: str) -> tuple[float, float, float, str]:
    """The short form many handheld radios send: latitude hidden in the address, the rest in binary."""
    if len(to) != 6 or len(text) < 8:
        raise ValueError("not Mic-E")
    digits = "".join(c if c.isdigit() else str(ord(c) - ord("A")) if "A" <= c <= "J" else str(ord(c) - ord("P")) for c in to)
    if not re.fullmatch(r"\d{6}", digits):  # K, L and Z stand for a digit left out on purpose
        raise ValueError("position made vague by the sender")
    high = [c >= "P" for c in to]
    lat = (int(digits[:2]) + int(digits[2:]) / 6000) * (1 if high[3] else -1)
    degrees, minutes, hundredths = (ord(c) - 28 for c in text[:3])
    degrees += 100 if high[4] else 0
    degrees -= 80 if 180 <= degrees <= 189 else 190 if 190 <= degrees <= 199 else 0
    minutes -= 60 if minutes >= 60 else 0
    lon = (degrees + (minutes + hundredths / 100) / 60) * (-1 if high[5] else 1)
    comment, alt = text[8:], math.nan
    coded = re.match(r".?([!-{]{3})\}", comment)
    if coded:
        alt, comment = _base91(coded[1]) - 10_000.0, comment[coded.end():]
    return _checked(lat, lon, alt, comment)


def _checked(lat: float, lon: float, alt: float, comment: str) -> tuple[float, float, float, str]:
    feet = re.search(r"/A=(-?\d{5,6})", comment)
    if feet:
        alt, comment = int(feet[1]) * FEET, comment[:feet.start()] + comment[feet.end():]
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        raise ValueError("no place on Earth")
    return lat, lon, alt, comment.strip()


# ------------------------------------------------------------------- sources


class AprsIs:
    """A listen-only connection to the APRS internet network. Connects again by itself when the line drops."""

    name = "APRS-IS"

    def __init__(self, calls: list[str], login: str = "", server: tuple[str, int] = SERVER):
        self.calls = [callsign(c) for c in calls]
        if not self.calls:
            raise AprsError("Give the callsign of at least one balloon.")
        # Every connection needs a name of its own, also when two laptops follow the same balloon.
        base = callsign(login or self.calls[0]).split("-")[0]
        self.login = f"{base[:6]}-{secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}{secrets.choice('ABCDEFGHJKLMNPQRSTUVWXYZ')}"
        self.server = server
        self.problem = ""
        self._line: socket.socket | None = None
        self._rest = b""
        self._heard = self._next_try = 0.0
        self._pause = RETRY[0]

    def _connect(self):
        self._line = socket.create_connection(self.server, timeout=10)
        names = "/".join(self.calls)
        command = f"user {self.login} pass -1 vers {CLIENT[0]} {CLIENT[1]} filter b/{names} o/{names}\r\n"
        self._line.sendall(command.encode("ascii"))
        self._rest, self._heard = b"", time.monotonic()

    def poll(self, wait: float) -> list[Fix]:
        until = time.monotonic() + wait
        while (left := until - time.monotonic()) > 0:
            try:
                if self._line is None:
                    if self._next_try - time.monotonic() > 0:
                        time.sleep(min(left, self._next_try - time.monotonic()))
                        continue
                    self._connect()
                self._line.settimeout(max(left, 0.01))
                fixes = self._read()
                if fixes:
                    return fixes
            except TimeoutError:
                if time.monotonic() - self._heard > SILENCE:
                    self._lost("it went silent")
            except OSError as exc:
                self._lost(str(exc) or type(exc).__name__)
        return []

    def _read(self) -> list[Fix]:
        data = self._line.recv(65_536)
        if not data:
            raise ConnectionError("the server closed the connection")
        self._heard = time.monotonic()
        *lines, self._rest = (self._rest + data).split(b"\n")
        self._rest = self._rest[-4096:]
        fixes = []
        for line in (raw.decode("latin-1").strip() for raw in lines):
            if not line.startswith("#"):
                fixes.append(parse(line, time.time()))
            elif line.startswith("# logresp"):  # the server has let us in
                self.problem, self._pause = "", RETRY[0]
            elif _REFUSAL.search(line):  # made-up callsigns such as N0CALL are not let in
                raise ConnectionRefusedError(f"it refused the callsign {self.login} ({line.strip('# ')}). Enter your own callsign")
        return [f for f in fixes if f and f.call in self.calls]

    def _lost(self, why: str):
        self.close()
        self.problem = f"No connection to {self.server[0]}: {why}. Trying again."
        self._next_try = time.monotonic() + self._pause
        self._pause = min(2 * self._pause, RETRY[1])

    def close(self):
        if self._line is not None:
            self._line.close()
        self._line = None


class AprsFi:
    """The last known position from aprs.fi, asked once a minute for all balloons together."""

    name = "aprs.fi"
    MOST = 20  # callsigns in one request

    def __init__(self, calls: list[str], key: str, session=None):
        self.calls = [callsign(c) for c in calls]
        self.key = str(key).strip()
        if not self.calls or len(self.calls) > self.MOST:
            raise AprsError(f"aprs.fi can follow 1 to {self.MOST} callsigns at a time.")
        if not self.key:
            raise AprsError("aprs.fi needs your API key. It is on your account page there, and it is free.")
        self.session = session or requests.Session()
        self.problem = ""
        self._next = 0.0
        self._pause = APRS_FI_INTERVAL

    def poll(self, wait: float) -> list[Fix]:
        left = self._next - time.monotonic()
        if left > 0:
            time.sleep(min(left, wait))
            return []
        fixes = self._ask()
        self._pause = min(2 * self._pause, 600.0) if self.problem else APRS_FI_INTERVAL
        self._next = time.monotonic() + self._pause
        return fixes

    def _ask(self) -> list[Fix]:
        query = {"name": ",".join(self.calls), "what": "loc", "apikey": self.key, "format": "json"}
        self.problem = ""
        try:
            reply = self.session.get(APRS_FI, params=query, timeout=15, headers={"User-Agent": "/".join(CLIENT)})
            answer = reply.json()
            if answer.get("result") != "ok":
                raise ValueError(answer.get("description") or f"HTTP {reply.status_code}")
            return [Fix(str(e["name"]).upper(), float(e.get("lasttime") or e["time"]), float(e["lat"]), float(e["lng"]),
                        float(e.get("altitude", math.nan)), str(e.get("comment", ""))) for e in answer.get("entries", [])]
        except requests.RequestException as exc:  # its text can hold the address, and with it the key
            self.problem = f"aprs.fi cannot be reached ({type(exc).__name__}). Trying again."
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            self.problem = f"aprs.fi refused: {str(exc).replace(self.key, '...')}."
        return []

    def close(self):
        self.session.close()


class Recorded:
    """Flights from the past, played back. ``clock`` says what time it is in the replay."""

    name = "replay"

    def __init__(self, tracks: dict[str, Track], clock: Callable[[], float]):
        self.fixes = sorted((Fix(call, float(t), float(lat), float(lon), float(alt)) for call, track in tracks.items()
                             for t, lat, lon, alt in zip(track.time, track.lat, track.lon, track.alt)), key=lambda f: f.time)
        self.clock = clock
        self.problem = ""
        self._at = 0

    def poll(self, wait: float) -> list[Fix]:
        time.sleep(wait)
        now, begin = self.clock(), self._at
        while self._at < len(self.fixes) and self.fixes[self._at].time <= now:
            self._at += 1
        return self.fixes[begin:self._at]

    @property
    def finished(self) -> bool:
        return self._at >= len(self.fixes)

    def close(self):
        pass
