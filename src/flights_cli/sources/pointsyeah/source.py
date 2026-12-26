"""PointsYeah award seats: search, then fetch every detail_url.

page_size caps at 50; `total` only on page 1.
A summary row's `cabin` and `miles` describe its cheapest match, and its detail page lists
routes in every cabin, so each route carries its own segment cabins.
"""

import time
from concurrent.futures import ThreadPoolExecutor

from ... import config
from ...net.proxy import Route
from ...net.web import Blocked, WebError, fetch_through, read_json, retry
from ..base import AWARD, Source, Unreadable, local_time, parse_rows, route_of

URL = "https://ai-api.pointsyeah.com/explorer/search"
KEY = "POINTSYEAH_API_KEY"
MAX_PAGES = 60
MAX_DETAILS_S = 240  # after this, the detail pages that are left count as failed


def _post(route, body):
    """One search page. A refused key or client is an error at once."""
    headers = {"X-API-Key": config.get(KEY)}

    def page():
        try:
            d = read_json(fetch_through(route, URL, body=body, headers=headers, timeout=60)[1])
        except Blocked as e:
            if e.wait:
                raise
            raise Blocked(f"{e}; check {KEY}", e.code) from None
        if "results" not in d:
            wait = 2 if d.keys() == {"message"} else None  # the first call sometimes answers only this
            raise WebError(d.get("message") or d.get("error") or "no results in the answer", wait=wait)
        return d

    return retry("pts", page)


def _summaries(route, origins, dests, start, end):
    """Summary rows for the airport lists and date window -> (rows, warnings)."""
    rows, total, reason = [], 0, "; use fewer dates or airports"
    for page in range(1, MAX_PAGES + 1):
        body = {
            "departure": {"airports": origins},
            "arrival": {"airports": dests},
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "sort": "miles",
            "pagination": {"page": page, "page_size": 50},
            "collection": False,
        }
        try:
            d = _post(route, body)
        except WebError as e:
            if page == 1:
                raise
            reason = f": {e}"  # the pages before this one still count
            break
        if page == 1:
            total = d.get("total") or 0
        items = d["results"] or []
        rows += items
        if len(rows) >= total or not items:
            break
        time.sleep(0.5)
    return rows, [f"read {len(rows)} of {total} award rows{reason}"] if len(rows) < total else []


def _detail(route, summary, deadline):
    """The routes on the detail page of a summary row, or None when it fails or the time is up."""

    def page():
        if time.monotonic() > deadline:
            raise WebError("the time is up")
        return read_json(fetch_through(route, summary["detail_url"])[1])["routes"]

    try:
        return retry("pts", page)
    except Exception:  # noqa: BLE001  one bad row or page must not cost the others
        return None


def _row(summary, rt):
    s, pay = rt["segments"], rt.get("payment", {})
    if not pay.get("miles"):
        return None
    legs = [[g[end]["airport"]["airport_code"] for end in ("departure_info", "arrival_info")] for g in s]
    # A bad time or number must fail here, where it costs only this row.
    dep, arr = local_time(s[0]["departure_info"]["date_time"]), local_time(s[-1]["arrival_info"]["date_time"])
    return {
        "prog": summary["program"],
        "miles": int(pay["miles"]),
        "tax": float(pay.get("tax") or 0),
        "seats": int(pay.get("seats") or 0),
        "flights": "+".join(g["flight"]["number"] for g in s),
        "from_": legs[0][0],
        "to": legs[-1][1],
        "route": route_of(legs),
        "date": dep[:10],
        "dep": dep,
        "arr": arr,
        "stops": len(s) - 1,
        "cabin": "/".join(g.get("cabin", "") for g in s),
        "seen": summary["detail_url"].split("/")[3],
    }


def search(origins, dests, start, end):
    """Every award route for the airport lists and date window -> (rows, warnings)."""
    route = Route()
    summaries, warnings = _summaries(route, origins, dests, start, end)
    deadline = time.monotonic() + MAX_DETAILS_S
    with ThreadPoolExecutor(16) as ex:
        details = list(ex.map(lambda x: _detail(route, x, deadline), summaries))
    routes = [(x, rt) for x, found in zip(summaries, details, strict=True) for rt in found or []]
    try:
        out = parse_rows(routes, lambda pair: _row(*pair))
    except Unreadable as e:
        out = e.rows
        warnings.append(str(e))
    if missed := details.count(None):
        warnings.append(f"{missed} of {len(details)} award detail pages failed")
    return out, warnings


def setup():
    return "" if config.get(KEY) else f"set {KEY} in your environment or in {config.config_dir() / '.env'}"


SOURCE = Source(
    "pts", "PointsYeah award seats, off unless --points (needs an API key)", search, kind=AWARD, setup=setup
)
