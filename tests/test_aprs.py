"""Hearing balloons: packets, the APRS-IS connection, aprs.fi and replays."""

import math
import socket
import threading

import numpy as np
import pytest
import requests

from shab import aprs
from shab.aprs import AprsError, AprsFi, AprsIs, Fix, Recorded, callsign, parse
from shab.flightdata import SensorLog, Track

NOW = 1_661_178_600.0  # 2022-08-22 14:30:00 UTC
PLAIN = "KI5ABC-7>APRS,WIDE2-1,qAR,N5XYZ:!3438.56N/10649.97WO180/012/A=005108 StrTrk 88 9 1.63V 26C 84259Pa"


# ------------------------------------------------------------------- packets


@pytest.mark.parametrize("packet, call, lat, lon, alt", [
    (PLAIN, "KI5ABC-7", 34.642667, -106.832833, 1556.9),
    ("KI5ABC-7>APRS,qAR,X:/143000h3438.56S/10649.97EO/A=005108", "KI5ABC-7", -34.642667, 106.832833, 1556.9),
    ("M0XER-4>APRS64,TF3RPF,WIDE2*,qAR,TF3SUT-2:!/.(M4I^C,O `DXa/A=040849|#B>@\"v90!+|", "M0XER-4", 64.119874, -19.070654, 12450.8),
    ("N5ABC>S32U6T,qAR,X:`(_f \x1fn[/\"4T}hi", "N5ABC", 33.427333, -12.129, 61.0),
    ("K5GND>APRS,qAR,X:;SHAB-1   *221430z3438.56N/10649.97WO/A=005108", "SHAB-1", 34.642667, -106.832833, 1556.9),
    ("K5GND>APRS,qAR,X:)SHAB!3438.56N/10649.97WO/A=005108", "SHAB", 34.642667, -106.832833, 1556.9),
    ("GATE>APRS:}" + PLAIN, "KI5ABC-7", 34.642667, -106.832833, 1556.9),
], ids=["plain", "with time, south and east", "compressed", "Mic-E", "object", "item", "passed on"])
def test_every_position_format_is_read(packet, call, lat, lon, alt):
    fix = parse(packet + "\r\n", NOW)
    assert (fix.call, fix.time) == (call, NOW)
    assert (fix.lat, fix.lon, fix.alt) == (pytest.approx(lat, abs=2e-6), pytest.approx(lon, abs=2e-6), pytest.approx(alt, abs=0.1))


def test_height_can_come_from_the_compressed_form_or_be_missing():
    assert parse("K5A>APRS:!/5L!!<*e7OS]S", NOW).alt == pytest.approx(1.002 ** ((ord("S") - 33) * 91 + ord("]") - 33) * 0.3048)
    assert math.isnan(parse("K5A>APRS:!3438.56N/10649.97WO no height", NOW).alt)


def test_a_precise_time_in_the_packet_is_used_unless_it_is_far_off():
    late = PLAIN.replace(":!", ":/142930h")
    assert parse(late, NOW).time == NOW - 30
    assert parse(late, NOW + 7200).time == NOW + 7200  # a clock that is two hours wrong
    assert parse(PLAIN.replace(":!", ":/235950h"), NOW - NOW % 86_400 + 5).time == NOW - NOW % 86_400 - 10  # across midnight


@pytest.mark.parametrize("packet", [
    "", "no colon", "K5A>APRS:", "K5A>APRS:>on the air", "K5A>APRS:T#005,1,2,3", "K5A>APRS:!0000.00N/00000.00EO", "K5A>APRS:!34",
    "K5A>APRS:!9938.56N/10649.97WO", "K5A>APRS:;SHORT", "K5A>APRS:)", "K5A>APRS:}", "K5A>AB:`xxxxxxxx", "K5A>S3KU6T:`(_f nOnOnO",
    "K5A>APRS:!\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff\xff", "}" * 50 + ":}" * 50,
])
def test_anything_else_is_ignored(packet):
    assert parse(packet, NOW) is None


@pytest.mark.parametrize("text", ["", "A", "KI5ABC-123", "KI5ABC 7", "K5A\r\nfilter r/0/0/9999", "K5A/K5B", "TOOLONGCALLSIGN"])
def test_only_callsigns_reach_the_server(text):
    with pytest.raises(AprsError, match="not an APRS callsign"):
        callsign(text)
    assert callsign(" ki5abc-7 ") == "KI5ABC-7"


# ------------------------------------------------------------------- the network


class Server:
    """An APRS-IS server that says what the test tells it to: one list of replies per connection."""

    def __init__(self, *visits):
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.address, self.logins = self.socket.getsockname(), []
        threading.Thread(target=self.serve, args=(visits,), daemon=True).start()

    def serve(self, visits):
        for replies in visits:
            line, _ = self.socket.accept()
            with line:
                line.sendall(b"# aprsc 3.0.2\r\n")
                self.logins.append(line.recv(1000).decode())
                for reply in replies:
                    line.sendall(reply)
                if replies is visits[-1]:
                    line.recv(1)  # stays open until the client leaves


LOGIN_OK = b"# logresp KI5ABC-AB unverified, server T2TEST\r\n"


def hear(source, seconds=3.0):
    fixes = source.poll(seconds)
    return [(f.call, round(f.alt)) for f in fixes]


def test_listens_without_a_password_and_only_for_the_balloons():
    server = Server([LOGIN_OK, PLAIN.replace("KI5ABC-7", "K5OTHER").encode() + b"\r\n", PLAIN.encode()[:40], PLAIN.encode()[40:] + b"\r\n"])
    source = AprsIs(["ki5abc-7", "KI5ABC-8"], server=server.address)
    assert hear(source) == [("KI5ABC-7", 1557)]
    assert source.problem == ""
    source.close()
    user, login, word, code = server.logins[0].split()[:4]
    assert (user, word, code) == ("user", "pass", "-1") and login.startswith("KI5ABC-") and len(login) <= 9
    assert login not in source.calls and server.logins[0].endswith("filter b/KI5ABC-7/KI5ABC-8 o/KI5ABC-7/KI5ABC-8\r\n")


def test_connects_again_after_the_line_drops(monkeypatch):
    monkeypatch.setattr(aprs, "RETRY", (0.05, 0.1))
    server = Server([LOGIN_OK], [LOGIN_OK, PLAIN.encode() + b"\r\n"])
    source = AprsIs(["KI5ABC-7"], server=server.address)
    assert hear(source) == [("KI5ABC-7", 1557)]
    assert len(server.logins) == 2 and source.problem == ""
    source.close()


def test_a_refused_callsign_is_explained():
    """What T2 servers answer to a placeholder such as N0CALL (seen on 2026-12-25)."""
    server = Server([b"# Login by user not allowed\r\n"])
    source = AprsIs(["KI5ABC-7"], login="N0CALL", server=server.address)
    assert hear(source, 0.5) == []
    assert "refused the callsign N0CALL-" in source.problem and "Enter your own callsign" in source.problem


def test_no_network_is_a_problem_to_show_and_not_a_crash():
    closed = socket.create_server(("127.0.0.1", 0))
    address = closed.getsockname()
    closed.close()
    source = AprsIs(["KI5ABC-7"], server=address)
    assert hear(source, 0.3) == [] and "Trying again" in source.problem


# ------------------------------------------------------------------- aprs.fi


class Site:
    """Stands in for a requests session."""

    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def get(self, url, params, **options):
        self.asked.append((url, params, options))
        if isinstance(self.answer, Exception):
            raise self.answer
        reply = requests.Response()
        reply.status_code, reply._content = 200, self.answer
        return reply

    def close(self):
        pass


ENTRY = (b'{"command":"get","result":"ok","what":"loc","found":1,"entries":[{"class":"a","name":"KI5ABC-7","type":"l","time":"1661178500",'
         b'"lasttime":"1661178560","lat":"34.64267","lng":"-106.83283","altitude":1556.92,"comment":"StrTrk"}]}')


def test_aprs_fi_is_asked_once_a_minute_for_all_balloons():
    site = Site(ENTRY)
    source = AprsFi(["KI5ABC-7", "KI5ABC-8"], "12345.secret", site)
    assert source.poll(0.01) == [Fix("KI5ABC-7", 1661178560.0, 34.64267, -106.83283, 1556.92, "StrTrk")]
    assert source.poll(0.01) == [] and len(site.asked) == 1
    url, query, options = site.asked[0]
    assert url.startswith("https://") and query["name"] == "KI5ABC-7,KI5ABC-8" and "shab" in options["headers"]["User-Agent"]


@pytest.mark.parametrize("answer, words", [
    (b'{"command":"get","result":"fail","code":"apikey-wrong","description":"authentication failed: wrong API key 12345.secret"}', "wrong API key"),
    (b"<html>busy</html>", "cannot be reached"), (b"[]", "refused"), (b'{"result":"ok","entries":[{"name":"X"}]}', "refused"),
    (requests.ConnectionError("https://api.aprs.fi/?apikey=12345.secret"), "cannot be reached"),
])
def test_aprs_fi_problems_never_show_the_key(answer, words):
    source = AprsFi(["KI5ABC-7"], "12345.secret", Site(answer))
    assert source.poll(0.01) == []
    assert words in source.problem and "secret" not in source.problem


def test_aprs_fi_needs_a_key():
    with pytest.raises(AprsError, match="API key"):
        AprsFi(["KI5ABC-7"], " ")


# ------------------------------------------------------------------- replays


def test_a_replay_gives_out_each_position_when_its_time_comes():
    t = np.array([0.0, 60, 120, 180])
    clock = iter([70.0, 70.0, 500.0])
    source = Recorded({"A": Track(t, t, t, t, SensorLog())}, lambda: next(clock))
    assert [f.time for f in source.poll(0)] == [0, 60] and source.poll(0) == [] and not source.finished
    assert [f.time for f in source.poll(0)] == [120, 180] and source.finished
