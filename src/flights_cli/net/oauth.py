"""OAuth login for sources that need an account: PKCE with a loopback redirect.

Tokens live in <config dir>/tokens/<name>.json, readable only by the user."""

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer

from .. import config
from .proxy import Route
from .web import WebError, fetch_through, read_json, retry

LOGIN_WAIT_S = 300


class LoginError(WebError):
    pass


@dataclass(frozen=True)
class Provider:
    name: str  # the source's --src name
    authorize_url: str
    token_url: str
    register_url: str
    scope: str

    @property
    def path(self):
        return config.config_dir() / "tokens" / f"{self.name}.json"

    def setup(self):
        """'' when a login is stored, else how to log in."""
        return "" if self.path.exists() else f"run `flights --login {self.name}`"


def _post(name, url, key, body, headers=None):
    """The JSON object that the server answers. It must hold `key`."""
    route = Route()
    reply = retry(name, lambda: read_json(fetch_through(route, url, body=body, headers=headers)[1]))
    if not isinstance(reply, dict) or key not in reply:
        raise LoginError(f"{url} sent no {key}")
    return reply


def _token(provider, client_id, **form):
    form = urllib.parse.urlencode({"client_id": client_id, **form}).encode()
    headers = {"Content-Type": "application/x-www-form-urlencoded"}
    tok = _post(provider.name, provider.token_url, "access_token", form, headers)
    return {**tok, "client_id": client_id, "expires_at": time.time() + float(tok.get("expires_in", 3600))}


def _save(path, tok):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        json.dump(tok, f)
    tmp.replace(path)


def login(provider, open_browser=webbrowser.open):
    """Register a client, send the user to the login page and store the token."""
    answer = {}

    class Callback(BaseHTTPRequestHandler):
        timeout = 5  # browsers open spare connections that never send a request

        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/callback":
                answer.update(urllib.parse.parse_qsl(url.query))
            self.send_response(200 if url.path == "/callback" else 404)
            self.end_headers()
            self.wfile.write(b"Login finished. Return to the terminal.")

        def log_message(self, *_):
            pass

    with HTTPServer(("127.0.0.1", 0), Callback) as server:
        redirect = f"http://127.0.0.1:{server.server_port}/callback"
        client = {
            "client_name": "Flight search CLI",
            "redirect_uris": [redirect],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        }
        client_id = _post(provider.name, provider.register_url, "client_id", client)["client_id"]
        verifier, state = secrets.token_urlsafe(64), secrets.token_urlsafe(24)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        query = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect,
            "scope": provider.scope,
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        url = f"{provider.authorize_url}?{urllib.parse.urlencode(query)}"
        print(f"Log in with your browser. If it does not open, go to:\n{url}", flush=True)
        open_browser(url)
        server.timeout, deadline = 1, time.monotonic() + LOGIN_WAIT_S
        while not answer and time.monotonic() < deadline:
            server.handle_request()
    if not answer:
        raise LoginError(f"{provider.name}: no login within {LOGIN_WAIT_S // 60} minutes")
    if answer.get("state") != state or "code" not in answer:
        raise LoginError(
            f"{provider.name}: login refused: {answer.get('error', 'the reply does not match this login')}"
        )
    tok = _token(
        provider,
        client_id,
        grant_type="authorization_code",
        code=answer["code"],
        redirect_uri=redirect,
        code_verifier=verifier,
    )
    _save(provider.path, tok)


def _try_lock(file):
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _take(lock):
    """Lock an open file. Another search can hold it while it refreshes the token."""
    deadline = time.monotonic() + LOGIN_WAIT_S
    while True:
        try:
            return _try_lock(lock)
        except (BlockingIOError, PermissionError):  # Windows reports a held lock as PermissionError
            if time.monotonic() > deadline:
                raise LoginError(f"another search does not release {lock.name}") from None
        time.sleep(0.1)


def access_token(provider):
    """The stored access token, refreshed when it is near expiry."""
    if todo := provider.setup():
        raise LoginError(f"{provider.name}: {todo}")
    # Parallel searches share one refresh token, so only one of them may use it.
    with provider.path.with_suffix(".lock").open("a") as lock:
        _take(lock)
        tok = json.loads(provider.path.read_text())
        if tok["expires_at"] <= time.time() + 120:
            try:
                tok |= _token(
                    provider, tok["client_id"], grant_type="refresh_token", refresh_token=tok.get("refresh_token", "")
                )
            except WebError as e:
                if e.code not in (400, 401):  # OAuth's answers for a token that is no longer valid
                    raise
                raise LoginError(
                    f"{provider.name}: token refresh failed (HTTP {e.code}); run `flights --login {provider.name}`",
                    e.code,
                ) from None
            _save(provider.path, tok)
        return tok["access_token"]
