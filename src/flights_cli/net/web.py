"""HTTP requests for sources, and the retry that every request goes through."""

import http.client
import json
import random
import threading
import time
import urllib.error
import urllib.request
from concurrent import futures

from .proxy import opener, redact

UA = "flight-search/1.0"
BLOCK_CODES = {403, 406, 418, 429}
TRIES = 4
LIMITED_S = 15  # first wait when a site limits this client and does not say for how long
GIVE_UP_S = 170  # no retry is due later than this after the first try
NOT_JSON = "the answer is not JSON; the site may be down or checking for bots"

on_backoff = None  # optional hook(source name, seconds) for progress displays
_cool = {}  # source name -> time.monotonic() before which nothing is sent
_cool_lock = threading.Lock()
_down = set()  # sources whose last call gave up


class WebError(RuntimeError):
    """wait: seconds before the first retry, or None when a retry cannot help."""

    def __init__(self, msg, code=None, wait=None):
        super().__init__(msg)
        self.code, self.wait, self.at = code, wait, time.monotonic()  # the wait counts from now


class Blocked(WebError):
    """The site refused this client: HTTP 403, 406, 418 or 429, or a bot check."""


def failure(msg, code=None, retry_after=None):
    """The error for an HTTP status, or for a network error when code is None."""
    wait = None
    if code == 429:
        wait = retry_after or LIMITED_S
    elif code is None or code == 408 or code >= 500:
        wait = retry_after or 1
    return (Blocked if code in BLOCK_CODES else WebError)(msg, code, wait)


def retry(name, call):
    """call(), tried again while its error has a wait. Each wait is double the last and holds every
    call of source `name`. After a call gives up, the others get one try each until one succeeds."""
    tries = 0
    while True:
        while (left := _cool.get(name, 0) - time.monotonic()) > 0:
            time.sleep(left)
        if not tries:
            start = time.monotonic()
        try:
            result = call()
        except WebError as e:
            if not e.wait:
                raise
            until = e.at + e.wait * 2**tries * random.uniform(1, 1.1)
            tries += 1
            if tries == TRIES or name in _down or until > start + GIVE_UP_S:
                _down.add(name)
                raise
        else:
            _down.discard(name)
            return result
        with _cool_lock:
            _cool[name] = max(_cool.get(name, 0), until)
        if hook := on_backoff:  # one read: the live view clears it from another thread
            hook(name, until - time.monotonic())


def read_json(text):
    """The JSON value of an answer. A site that is down can answer with a page, so that is worth a retry."""
    try:
        return json.loads(text)
    except ValueError:
        raise failure(NOT_JSON) from None


def _retry_after(headers, body):
    """Seconds from a Retry-After header or a Cloudflare JSON body, else None."""
    v = headers.get("Retry-After", "").strip()
    if v.isdigit():
        return int(v)
    try:
        return int(json.loads(body).get("retry_after"))
    except (ValueError, AttributeError, TypeError):
        return None


def _within(seconds, call):
    """call(), or a TimeoutError after `seconds`. It runs in a thread, because a socket timeout starts
    again with each byte."""
    result = futures.Future()

    def run():
        try:
            result.set_result(call())
        except Exception as e:  # noqa: BLE001  the caller gets it
            result.set_exception(e)

    threading.Thread(target=run, daemon=True).start()
    if not futures.wait([result], seconds).done:
        raise TimeoutError(f"no complete answer in {seconds} s")
    return result.result()


def fetch(url, body=None, headers=None, timeout=30, proxy=None):
    """One request -> (response headers, text), complete within `timeout` seconds. A body is sent with
    POST: bytes as they are, else as JSON."""
    data = body if body is None or isinstance(body, bytes) else json.dumps(body).encode()
    req = urllib.request.Request(url, data, {"Content-Type": "application/json", "User-Agent": UA, **(headers or {})})

    def request():
        try:
            with opener(proxy).open(req, timeout=timeout) as r:
                return r.headers, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()[:4000].decode("utf-8", "replace")
            except (OSError, http.client.HTTPException):  # a cut-off body must not hide the status
                raw = ""
            raise failure(f"HTTP {e.code} from {url}: {raw[:200]!r}", e.code, _retry_after(e.headers, raw)) from None

    return _within(timeout, request)


def fetch_by(px, url, **options):
    """fetch through exit `px`. A network error or an HTML page is a passing problem."""
    try:
        answer = fetch(url, proxy=px, **options)
    except (OSError, http.client.HTTPException) as e:
        raise failure(redact(f"{type(e).__name__}: {e}")) from None
    if answer[1].lstrip().startswith("<"):
        raise failure(NOT_JSON)
    return answer


def exits_failed(errors):
    """The error to raise when every exit failed, from {exit: error}. It is the direct connection's, so that a
    proxy never makes a result worse. A proxy only adds what is wrong with it, and a reason to try again."""
    error = errors[None]
    text = redact(error)[:80]  # the output shows 160 characters of an error
    for px, e in errors.items():
        if not error.wait and e.wait:
            error.wait, error.at = e.wait, e.at
        if px and not e.code:
            error.args = (f"{text}; by proxy: {redact(e)[:65]}",)
    return error


def through(route, call):
    """call(exit) with the exit in use, then with each other exit until one succeeds. After the direct
    connection, only a refusal or a passing problem that is not an HTTP status goes to the next exit."""
    errors = {}
    while left := [px for px in (route.exit, *route.exits) if px not in errors]:
        px = left[0]
        try:
            return call(px)
        except WebError as e:
            if px is None and not isinstance(e, Blocked) and (e.code or not e.wait):
                raise
            errors[px] = e
            route.advance(px)
    raise exits_failed(errors)


def fetch_through(route, url, **options):
    """fetch through the route's exits."""
    return through(route, lambda px: fetch_by(px, url, **options))
