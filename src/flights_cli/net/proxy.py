"""Network exits: a direct connection first, then the optional proxies in FLIGHTS_PROXIES."""

import base64
import re
import threading
import urllib.request
from urllib.parse import unquote

from .. import config

# [http://][user[:password]@]host:port[/]
PROXY = re.compile(r"(?:http://)?(([^\s/?#\\:][^\s/?#\\]*@)?(\[[\da-f:]+\]|[\w-]+(\.[\w-]+)*):\d+)/?", re.IGNORECASE)


def exits():
    """Exits in the order to try them. None is the machine's own connection."""
    found = [None]
    for n, proxy in enumerate(config.get_list("FLIGHTS_PROXIES"), 1):
        if not (m := PROXY.fullmatch(proxy)):
            raise ValueError(
                f"FLIGHTS_PROXIES: entry {n} is not like http://user:password@host:8080. Only http:// proxies "
                "work, and / ? # in a password must be %2F %3F %23"
            )
        found.append(f"http://{m[1]}")
    return found


def redact(text):
    """Hide user:password@ in proxy addresses."""
    return re.sub(r"\S+@", "***@", str(text))


class _ProxyHandler(urllib.request.ProxyHandler):
    """Also sends a login without a password, which urllib leaves out."""

    def proxy_open(self, req, proxy, scheme):
        site = req.host
        answer = super().proxy_open(req, proxy, scheme)
        user, _, password = proxy.removeprefix("http://").rpartition("@")[0].partition(":")
        if user and not password and req.host != site:
            login = base64.b64encode(f"{unquote(user)}:".encode()).decode()
            req.add_header("Proxy-Authorization", f"Basic {login}")
        return answer


def opener(proxy):
    """urllib opener through a proxy URL (None = the machine's own connection)."""
    return urllib.request.build_opener(_ProxyHandler({"https": proxy, "http": proxy} if proxy else None))


class Route:
    """The exit one client uses now. Threads share it: each failure moves every later
    request to the next exit, and after the last exit comes the first."""

    def __init__(self):
        self.exits = exits()
        self.i = 0
        self._lock = threading.Lock()

    @property
    def exit(self):
        return self.exits[self.i]

    def advance(self, failed):
        """Move past exit `failed` unless another thread already did."""
        with self._lock:
            if self.exit == failed:
                self.i = (self.i + 1) % len(self.exits)
