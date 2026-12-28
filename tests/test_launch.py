"""Starting the dashboard with a double click: which port it takes, and when it opens the browser."""

import json
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import requests

from shab.cli import main
from shab.web import launch


@pytest.fixture
def opened(monkeypatch):
    """The addresses that would have been opened in the browser."""
    urls = []
    monkeypatch.setattr(launch.webbrowser, "open", urls.append)
    return urls


@pytest.fixture
def program():
    """Another program on this computer that answers every request with the same JSON."""
    servers = []

    def start(answer) -> int:
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(answer).encode())

            def log_message(self, *_):
                pass

        servers.append(HTTPServer(("127.0.0.1", 0), Handler))
        threading.Thread(target=servers[-1].serve_forever, daemon=True).start()
        return servers[-1].server_port

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def test_a_second_start_opens_the_dashboard_that_already_runs(capsys, opened, program):
    port = program({"ready": True, "error": ""})
    assert main(["serve", "--open", "--port", str(port)]) == 0
    assert opened == [f"http://127.0.0.1:{port}"] and "already runs" in capsys.readouterr().out


def test_ports_of_other_programs_are_passed_over(monkeypatch, opened, program):
    port, started = program(["something else"]), []
    monkeypatch.setattr(launch, "_is_free", lambda _host, candidate: candidate == port + 2)
    monkeypatch.setattr(launch._Server, "run", lambda self: started.append(self.config.port))
    launch.serve("127.0.0.1", port)
    assert started == [port + 2] and opened == []


def test_no_free_port_is_explained(capsys, monkeypatch, opened):
    monkeypatch.setattr(launch, "_is_free", lambda *_: False)
    monkeypatch.setattr(launch, "_is_dashboard", lambda _: False)
    assert main(["serve", "--open"]) == 1
    assert "--port" in capsys.readouterr().err and opened == []


def test_the_browser_opens_when_the_page_can_be_loaded(monkeypatch):
    answers, servers = [], []
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]

    class Server(launch._Server):
        def __init__(self, config):
            super().__init__(config)
            servers.append(self)

    def browser(url):
        threading.Thread(target=lambda: (answers.append(requests.get(url, timeout=30)), setattr(servers[0], "should_exit", True))).start()

    monkeypatch.setattr(launch, "_Server", Server)
    monkeypatch.setattr(launch.webbrowser, "open", browser)
    launch.serve("127.0.0.1", port)
    deadline = time.monotonic() + 30
    while not answers and time.monotonic() < deadline:
        time.sleep(0.05)
    assert answers[0].status_code == 200 and "<html" in answers[0].text
