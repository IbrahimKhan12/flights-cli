"""The network layer against local servers."""

import base64
import datetime as dt
import hashlib
import json
import os
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import Future
from contextlib import nullcontext

import primp
import pytest

from flights_cli.net import mcp, oauth, proxy, web
from flights_cli.net.web import Blocked
from flights_cli.query import Filters
from flights_cli.sources.airlines.frontier import source as frontier
from flights_cli.sources.google_flights import patched
from flights_cli.sources.google_flights import source as google_flights

DEAD = "http://127.0.0.1:1"  # a proxy that refuses every connection


def only_by_proxy(answer):
    """A site that refuses direct requests. A proxied request carries an absolute URL."""
    return lambda path, *_: (200, answer) if path.startswith("http://") else (403, {})


def test_a_blocked_mcp_call_moves_to_the_proxies(serve, monkeypatch):
    with serve(only_by_proxy({"result": {"structuredContent": {"via": "proxy"}}})) as url:
        monkeypatch.setenv("FLIGHTS_PROXIES", url)
        assert mcp.call(url, "search", {}, "via") == "proxy"


@pytest.mark.parametrize(
    "proxied",
    [
        (503, {}),
        (200, "<html>Are you a robot?</html>"),
        (200, {"result": {"isError": True, "content": [{"text": "Too many requests, try again in 5 seconds"}]}}),
    ],
)
def test_a_proxy_that_fails_gives_the_same_results_as_no_proxy(serve, monkeypatch, proxied):
    answer = (200, {"result": {"structuredContent": {"via": "direct"}}})
    direct = [(429, {}), answer, answer]  # the site limits only the first request
    with serve(lambda path, *_: proxied if path.startswith("http://") else direct.pop(0)) as url:
        monkeypatch.setenv("FLIGHTS_PROXIES", url)
        calls = [web.retry("demo", lambda: mcp.call(url, "search", {}, "via")) for _ in range(2)]
    assert calls == ["direct", "direct"]


CUT_OFF = (200, "{", {"Content-Length": "9"})


@pytest.mark.parametrize(
    "direct, proxied, waits, error",
    [
        ((403, {}), [], [1, 2, 4], "HTTP 403.*proxy: URLError.*(refused|WinError 10061)"),
        ((429, {}), [(403, {})] * 4, [15, 30, 60], "HTTP 429"),
        ((404, {}), [], [], "HTTP 404"),
        ((403, {}), [(503, {}), (200, {})], [1], None),
        (CUT_OFF, [(200, {})], [], None),
        ((200, "<html>Down for maintenance</html>"), [(200, {})], [], None),
    ],
)
def test_a_retry_asks_every_exit_and_reports_the_direct_error(serve, clock, monkeypatch, direct, proxied, waits, error):
    def reply(path, body, headers):
        return proxied.pop(0) if path.startswith("http://") else direct

    with serve(reply) as url, pytest.raises(web.WebError, match=error) if error else nullcontext():
        monkeypatch.setenv("FLIGHTS_PROXIES", url if proxied else DEAD)
        route = proxy.Route()
        web.retry("demo", lambda: web.fetch_through(route, url))
    assert (proxied, clock.waits) == ([], waits)


@pytest.mark.parametrize("source, refusal", [(google_flights, (200, "captcha")), (frontier, (429, ""))])
def test_a_dead_proxy_does_not_hide_a_refusal(serve, clock, monkeypatch, source, refusal):
    left = [refusal] * 4
    monkeypatch.setenv("FLIGHTS_PROXIES", DEAD)
    with serve(lambda *_: left.pop()) as url, pytest.raises(Blocked):
        monkeypatch.setattr(patched.fetcher, "URL", url)
        monkeypatch.setattr(frontier, "url", lambda *_: url)
        source.search("SEA", "LAX", dt.date(2027, 1, 20), Filters())
    assert (left, clock.waits) == ([], [15, 30, 60])


def test_the_time_that_a_slow_proxy_takes_counts_as_waiting(serve, clock, monkeypatch):
    direct = [(429, {}, {"Retry-After": "100"}), (200, {})]

    def reply(path, body, headers):
        if path.startswith("http://"):
            clock.now += 90
            return 503, {}
        return direct.pop(0)

    with serve(reply) as url:
        monkeypatch.setenv("FLIGHTS_PROXIES", url)
        route = proxy.Route()
        web.retry("demo", lambda: web.fetch_through(route, url))
    assert clock.waits == [10]


def test_a_stream_of_pings_ends_at_the_timeout(serve):
    def pings():
        for _ in range(40):
            yield ": ping\n\n"
            time.sleep(0.05)

    with serve(lambda *_: (200, pings())) as url, pytest.raises(TimeoutError):
        web.fetch(url, timeout=0.2)


def message(**fields):
    return "data: " + json.dumps(fields) + "\n\n"


NOTE = message(method="notifications/message", params={"data": "searching"})
ANSWER = message(id=1, result={"structuredContent": {"flights": ["AS 505"]}})


@pytest.mark.parametrize(
    "stream",
    [
        NOTE + ANSWER,
        ANSWER + NOTE,
        ANSWER + "data:\n\n",
        "data:\n\n" + ANSWER,
        ": ping\n\nevent: message\nid: 1\n" + ANSWER + ": ping\n\n",
        ANSWER.replace(", ", ",\ndata: "),
        (NOTE + ANSWER.replace(", ", ",\ndata: ")).replace("\n", "\r\n"),
    ],
)
def test_an_mcp_answer_is_found_in_any_legal_stream(serve, stream):
    with serve(lambda *_: (200, stream)) as url:
        assert mcp.call(url, "search", {}, "flights") == ["AS 505"]


def test_an_mcp_answer_keeps_unicode_line_breaks(serve):
    answer = json.dumps({"result": {"structuredContent": {"flights": ["a\u2028b\x85c"]}}}, ensure_ascii=False)
    with serve(lambda *_: (200, f"data: {answer}\n\n")) as url:
        assert mcp.call(url, "search", {}, "flights") == ["a\u2028b\x85c"]


@pytest.mark.parametrize(
    "answer, wait",
    [
        ("Too many requests, try again in 7 seconds", 7),
        ("Try again in 0 seconds", 1),
        ("Too many requests", 15),
        ("Internal error", 5),
        ("Unknown airport XXX", None),
    ],
)
@pytest.mark.parametrize("kind", ["tool", "rpc"])
def test_an_mcp_error_gets_a_wait_only_for_a_passing_problem(serve, kind, answer, wait):
    tool = {"result": {"isError": True, "content": [{"type": "text", "text": answer}]}}
    reply = tool if kind == "tool" else {"error": {"code": -32000, "message": answer}}
    with serve(lambda *_: (200, reply)) as url, pytest.raises(web.WebError, match=answer) as failure:
        mcp.call(url, "search", {}, "flights")
    assert failure.value.wait == wait


@pytest.mark.parametrize("first", [NOTE, "<html>Down for maintenance</html>", "upstream error"])
def test_an_mcp_reply_without_an_answer_is_asked_for_again(serve, clock, first):
    left = [first, ANSWER]
    with serve(lambda *_: (200, left.pop(0))) as url:
        assert web.retry("demo", lambda: mcp.call(url, "search", {}, "flights")) == ["AS 505"]
    assert clock.waits == [1]


LIMITED = (429, {"retry_after": 60})


@pytest.mark.parametrize(
    "replies, waits, error",
    [
        ([(503, {}), (503, {}), (200, {})], [1, 2], None),
        ([(429, {})] * 4, [15, 30, 60], "HTTP 429"),
        ([LIMITED, (200, {})], [60], None),
        ([LIMITED, LIMITED], [60], "HTTP 429"),  # a third try would come too late
        ([(503, {})] * 4, [1, 2, 4], "HTTP 503"),
        ([(404, {})], [], "HTTP 404"),
        ([(403, {})], [], "HTTP 403"),
        ([(408, {}), (200, {})], [1], None),
        ([CUT_OFF, (200, {})], [1], None),
        ([(429, "9\r\n{", {"Transfer-Encoding": "chunked", "Retry-After": "20"}), (200, {})], [20], None),
    ],
)
def test_a_failed_request_is_retried_only_when_that_can_help(serve, clock, replies, waits, error):
    left = list(replies)
    with serve(lambda *_: left.pop(0)) as url, pytest.raises(web.WebError, match=error) if error else nullcontext():
        web.retry("demo", lambda: web.fetch_through(proxy.Route(), url))
    assert (left, clock.waits) == ([], waits)


def test_a_pause_holds_the_other_calls_of_the_source(clock, monkeypatch):
    sent, answers = [], [web.WebError("busy", wait=5), None]

    def limited_once():
        if error := answers.pop(0):
            raise error

    monkeypatch.setattr(web, "on_backoff", lambda name, _: web.retry(name, lambda: sent.append(clock.now)))
    web.retry("demo", limited_once)
    assert sent == [1005]


def test_after_one_call_gives_up_the_others_do_not_wait(clock):
    def tries(call):
        clock.waits.clear()
        with pytest.raises(web.WebError):
            web.retry("demo", call)
        return len(clock.waits) + 1

    def down():
        raise web.failure("no route to host")

    assert [tries(down), tries(down)] == [4, 1]
    web.retry("demo", lambda: "up again")
    assert tries(down) == 4


def test_every_accepted_proxy_form_works_in_both_http_clients(serve, monkeypatch):
    logins = {
        "http://user:pa(ss@HOST": "user:pa(ss",
        "http://us%40er:p%3Ass@HOST/": "us@er:p:ss",
        "user:pass@HOST/": "user:pass",
        "HOST/": None,
        "http://KEY@HOST": "KEY:",
        "KEY:@HOST": "KEY:",
    }

    def reply(path, body, headers):
        login = headers["Proxy-Authorization"]
        return 200, [path, login and base64.b64decode(login.removeprefix("Basic ")).decode()]

    with serve(reply) as url:
        forms = [form.replace("HOST", url.removeprefix("http://")) for form in logins]
        monkeypatch.setenv("FLIGHTS_PROXIES", f"[{' '.join(forms)}]")
        direct, *proxies = proxy.exits()
        by_urllib = [json.loads(web.fetch("http://site/", proxy=px)[1]) for px in proxies]
        by_primp = [primp.Client(proxy=px).get("http://site/").json() for px in proxies]
    assert direct is None
    assert by_urllib == by_primp == [["http://site/", login] for login in logins.values()]
    monkeypatch.setenv("FLIGHTS_PROXIES", "[::1]:1080")
    assert proxy.exits() == [None, "http://[::1]:1080"]


@pytest.mark.parametrize(
    "entry",
    [
        "socks5://user:SECRET@host:1080",
        "https://user:SECRET@host:443",
        "http://user:SECRET@host",  # urllib and primp use different default ports
        "http://:SECRET@host:80",
        "http://user:SECRET#1@host:80",
        "http://user:SECRET@host..com:80",
    ],
)
def test_a_proxy_form_that_fails_in_some_source_is_refused(monkeypatch, entry):
    monkeypatch.setenv("FLIGHTS_PROXIES", f"http://host:1,{entry}")
    with pytest.raises(ValueError, match="entry 2 is not like") as refusal:
        proxy.exits()
    assert "SECRET" not in str(refusal.value)


@pytest.fixture
def auth_server(serve):
    """OAuth server that checks PKCE and issues numbered tokens. Yields (provider, browser, forms)."""
    sent, forms = {}, []

    def reply(path, body, headers):
        if path == "/register":
            return 200, {"client_id": "c1"}
        form = dict(urllib.parse.parse_qsl(body.decode()))
        forms.append(form)
        if form["grant_type"] == "authorization_code":
            digest = hashlib.sha256(form["code_verifier"].encode()).digest()
            if base64.urlsafe_b64encode(digest).rstrip(b"=").decode() != sent["code_challenge"]:
                return 400, {}
        return 200, {"access_token": f"a{len(forms)}", "refresh_token": f"r{len(forms)}", "expires_in": 3600}

    def browser(url, state=None):
        sent.update(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        back = sent["redirect_uri"] + "?" + urllib.parse.urlencode({"code": "x", "state": state or sent["state"]})
        threading.Thread(target=lambda: urllib.request.urlopen(back).read(), daemon=True).start()

    with serve(reply) as url:
        yield oauth.Provider("demo", url + "/a", url + "/token", url + "/register", "s"), browser, forms


def test_login_stores_a_private_token_and_refreshes_it_near_expiry(auth_server):
    provider, browser, forms = auth_server
    assert "flights --login demo" in provider.setup()
    oauth.login(provider, browser)
    assert (provider.setup(), oauth.access_token(provider)) == ("", "a1")
    assert os.name == "nt" or provider.path.stat().st_mode & 0o777 == 0o600  # Windows has no file modes

    stored = json.loads(provider.path.read_text())
    provider.path.write_text(json.dumps({**stored, "expires_at": time.time() + 60}))
    assert [oauth.access_token(provider), oauth.access_token(provider)] == ["a2", "a2"]
    assert (forms[1]["grant_type"], forms[1]["refresh_token"], len(forms)) == ("refresh_token", "r1", 2)
    assert json.loads(provider.path.read_text())["refresh_token"] == "r2"


def test_login_refuses_a_reply_with_the_wrong_state(auth_server):
    provider, browser, _ = auth_server
    with pytest.raises(oauth.LoginError, match="login refused"):
        oauth.login(provider, lambda url: browser(url, state="forged"))
    assert not provider.path.exists()


def test_login_reports_a_reply_without_a_client_id(serve):
    with serve(lambda *_: (200, {"error": "closed"})) as url, pytest.raises(oauth.LoginError, match="client_id"):
        oauth.login(oauth.Provider("demo", url, url, url, "s"), lambda url: None)


def expired_login(url):
    provider = oauth.Provider("demo", url, url + "/token", url, "s")
    provider.path.parent.mkdir()
    provider.path.write_text(json.dumps({"access_token": "old", "client_id": "c1", "expires_at": 0}))
    return provider


def test_a_token_that_another_process_never_releases_is_an_error(monkeypatch):
    provider = expired_login("http://site")
    monkeypatch.setattr(oauth, "LOGIN_WAIT_S", 0)
    result = Future()

    def wait_for_token():
        try:
            oauth.access_token(provider)
        except web.WebError as e:
            result.set_result(str(e))

    with provider.path.with_suffix(".lock").open("a") as lock:
        oauth._take(lock)
        threading.Thread(target=wait_for_token, daemon=True).start()
        assert "another search" in result.result(timeout=5)


def test_token_refresh_uses_the_proxies(serve, monkeypatch):
    with serve(only_by_proxy({"access_token": "new"})) as url:
        monkeypatch.setenv("FLIGHTS_PROXIES", url)
        assert oauth.access_token(expired_login(url)) == "new"


@pytest.mark.parametrize("status, error, waits", [(400, "flights --login demo", []), (503, "HTTP 503", [1, 2, 4])])
def test_only_a_refused_refresh_asks_for_a_new_login(serve, clock, status, error, waits):
    with serve(lambda *_: (status, {})) as url, pytest.raises(web.WebError, match=error) as failure:
        oauth.access_token(expired_login(url))
    assert (failure.value.code, clock.waits) == (status, waits)
