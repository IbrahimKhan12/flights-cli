"""LetsFG's web API: a deep search of airlines, travel sites and split tickets."""

import time

from ...net import oauth
from ...net.proxy import Route
from ...net.web import WebError, fetch_through, read_json, retry
from ..base import DEEP, IATA_CABINS, Source, Unreadable, fare, parse_rows, route_of

URL = "https://letsfg.co"
AUTH = oauth.Provider(
    "lfg",
    f"{URL}/connect",
    f"{URL}/developers/api/oauth/token",
    f"{URL}/developers/api/oauth/register",
    "flights:search",
)
RUNNING = {"pending", "running", "searching"}
POLL_S = 3
MAX_WAIT_S = 240


def _call(route, path, body=None):
    headers = {"Authorization": f"Bearer {oauth.access_token(AUTH)}"}
    try:
        return retry(AUTH.name, lambda: read_json(fetch_through(route, URL + path, body=body, headers=headers)[1]))
    except WebError as e:
        if e.code == 401:
            raise WebError(f"LetsFG refused the login; run `flights --login {AUTH.name}`", 401) from None
        raise


def search(origin, dest, day, filters):
    """One search covers every airport of both metros (SEA->LAX includes SNA, LGB, ONT, BUR)."""
    route = Route()
    body = {
        "origin": origin,
        "destination": dest,
        "date_from": day.isoformat(),
        "adults": 1,
        "currency": "USD",
        "origin_all_airports": True,
        "destination_all_airports": True,
    }
    if filters.cabin != "economy":
        body["cabin"] = IATA_CABINS[filters.cabin]  # LetsFG ignores a cabin name and returns economy
    search_id = _call(route, "/api/search", body)["search_id"]
    offers, error = _poll(route, search_id)
    if error and not offers:
        raise error
    try:
        rows = parse_rows(offers, lambda offer: _row(offer, search_id, filters.airlines))
    except Unreadable as e:
        raise Unreadable(f"{e}; {error}", e.rows) if error else e from None
    if error:
        raise Unreadable(str(error), rows)
    return rows


def _poll(route, search_id):
    """(offers, error) of a search when it ends or the time is up. error is None when the answer is complete."""
    deadline = time.monotonic() + MAX_WAIT_S
    offers, error, wait = [], None, POLL_S
    while time.monotonic() + wait < deadline:
        time.sleep(wait)
        try:
            result = _call(route, f"/api/results/{search_id}")
        except WebError as e:
            if not e.wait:
                return offers, e
            error, wait = e, max(POLL_S, e.wait)  # one failed poll must not lose the search
            continue
        error, wait = None, POLL_S
        status, offers = result.get("status"), result.get("offers") or offers
        if status not in {"completed", *RUNNING}:
            return offers, RuntimeError(f"search stopped with status {status!r}")
        # Cheaper split tickets can arrive after "completed", while a pending flag is set.
        if status == "completed" and not (result.get("split_ticket_pending") or result.get("gf_enrich_pending")):
            return result["offers"], None
    return offers, error or RuntimeError(f"no {'full ' if offers else ''}answer within {MAX_WAIT_S // 60} minutes")


def _row(offer, search_id, airlines):
    tickets = offer.get("trip_breakdown") or [offer]
    if airlines and any(t["airline_code"] not in airlines for t in tickets):
        return None
    # A nonstop can come without segments, and a segment without its number. The offer describes its first flight.
    segments = offer.get("segments") or [offer]
    numbers = [s.get("flight_number") for s in segments]
    numbers[0] = numbers[0] or offer.get("flight_number")
    return fare(
        price=offer["price"],
        airline=", ".join(dict.fromkeys(s["airline"] for s in segments)),
        flights="+".join(numbers) if all(numbers) else "",
        from_=offer["origin"],
        to=offer["destination"],
        route=route_of([(s["origin"], s["destination"]) for s in segments]),
        stops=max(offer["stops"], len(segments) - 1),
        dep=offer["departure_time"],
        arr=offer["arrival_time"],
        note=_note(offer, len(tickets)),
        link=f"{URL}/en?stage=results&sid={search_id}&offer={offer['id']}&cur=USD",
    )


def _note(offer, tickets):
    """LetsFG marks separate tickets in the offer or in its conditions, as true or as 'true'."""
    places = offer, offer.get("conditions") or {}
    if offer.get("is_combo") or tickets > 1 or any(str(p.get("split_ticket")).lower() == "true" for p in places):
        return "split ticket"
    return "self-transfer" if any(p.get("self_transfer") for p in places) else ""


SOURCE = Source(
    "lfg",
    "LetsFG deep search of airlines, travel sites and split tickets, usually under 2 min (needs a login)",
    search,
    kind=DEEP,
    parallel=6,
    setup=AUTH.setup,
)
