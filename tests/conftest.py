import datetime as dt
import json
import threading
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from flights_cli import query
from flights_cli.net import mcp, web


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """An empty config directory, no settings or proxies from the developer's machine, and no MCP route in use."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    for name in ("POINTSYEAH_API_KEY", "FLIGHTS_SOURCES", "FLIGHTS_PROGRAMS", "FLIGHTS_GROUPS", "FLIGHTS_PROXIES"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(urllib.request, "getproxies", dict)
    monkeypatch.setattr(urllib.request, "proxy_bypass", lambda host: False)
    monkeypatch.setattr(mcp, "_routes", {})
    config = tmp_path / "flights-cli"
    config.mkdir()
    return config


@pytest.fixture(autouse=True)
def christmas_eve(monkeypatch):
    """Today is 2026-12-24, so the dates in the tests stay in the future."""
    monkeypatch.setattr(query, "now", lambda: dt.datetime(2026, 12, 24, 12, tzinfo=dt.timezone.utc))


class Clock:
    """Time that passes only in sleep()."""

    def __init__(self):
        self.now, self.waits = 1000, []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.waits.append(seconds)


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    """Retries wait on this clock, without jitter, and start with no source paused or down."""
    clock = Clock()
    monkeypatch.setattr(web, "time", clock)
    monkeypatch.setattr(web.random, "uniform", lambda low, high: low)
    monkeypatch.setattr(web, "_cool", {})
    monkeypatch.setattr(web, "_down", set())
    return clock


@contextmanager
def _serve(reply):
    """Local HTTP server. reply(path, body, headers) -> (status, value[, headers]). The value is JSON,
    a str to send as it is, or an iterator of str to send one by one."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            status, value, *headers = reply(self.path, body, self.headers)
            self.send_response(status)
            for header in dict(*headers).items():
                self.send_header(*header)
            self.end_headers()
            for part in value if isinstance(value, Iterator) else [value]:
                self.wfile.write((part if isinstance(part, str) else json.dumps(part)).encode())

        do_GET = do_POST

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def serve():
    return _serve
