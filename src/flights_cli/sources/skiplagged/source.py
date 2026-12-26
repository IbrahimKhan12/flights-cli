"""Skiplagged's public MCP server, with hidden-city fares."""

import re
from urllib.parse import unquote

from ...net import mcp
from ...net.web import retry
from ..base import Source, fare, parse_rows, route_of

URL = "https://mcp.skiplagged.com/mcp"


def _flights(trip_id):
    # "SEA-LAS-2026-12-10-trip=F94204~"  or  "...trip=AS678~AS1234~"
    part = trip_id.split("trip=", 1)[-1].replace("-", "~")
    return "+".join(x[:2] + " " + x[2:] for x in part.split("~") if x)


def _route(link, flights):
    """'SEA-SFO-LAX' from the legs in a deep link, or ''. A hidden-city ticket has more legs than the traveler's."""
    legs = re.findall(r'"([A-Z]{3})","[^"]+","([A-Z]{3})"', unquote(link or ""))[:flights]
    return route_of(legs) if legs else ""


def _minutes(clock):
    return int(clock[:2]) * 60 + int(clock[3:])


def search(origin, dest, day, filters):
    args = {
        "origin": origin,
        "destination": dest,
        "departureDate": day.isoformat(),
        "sort": "price",
        "limit": 100,
        "fareClass": filters.cabin,
        "currency": "USD",
    }
    if filters.max_stops is not None:
        args["maxStops"] = "one" if filters.max_stops < 2 else "many"
    if filters.max_stops == 0:
        # A flight that stops under one number can be listed a second time as a partner's nonstop. "none" returns
        # only that row. The fastest 100 hold every nonstop, and also the row with the stop, which merge() needs.
        args["sort"] = "duration"
    if filters.airlines:
        args["preferredAirlines"] = filters.airlines
    if filters.after:
        args["departureTimeEarliest"] = _minutes(filters.after)
    if filters.before:
        args["departureTimeLatest"] = _minutes(filters.before)
    if filters.arrive_by:
        args["arrivalTimeLatest"] = _minutes(filters.arrive_by)
    return parse_rows(retry("sky", lambda: mcp.call(URL, "sk_flights_search", args, "flights")), _row)


def _row(f):
    attrs, price, flights = f.get("attributes") or [], f.get("price") or {}, _flights(f.get("id", ""))
    stops = flights.count("+")
    return fare(
        price=price.get("usdAmount") or price.get("amount"),
        airline=f.get("airlines", ""),
        flights=flights,
        from_=f["departure"]["airport"],
        to=f["arrival"]["airport"],
        stops=stops,
        route=_route(f.get("deepLink"), stops + 1),
        dep=f["departure"]["dateTime"],
        arr=f["arrival"]["dateTime"],
        link=f.get("deepLink"),
        hidden_city="hidden-city" in attrs,
        note="self-transfer" if "virtual-interline" in attrs else "",
    )


# Skiplagged's Cloudflare returns 429 above about 2 calls at once.
SOURCE = Source("sky", "Skiplagged, with hidden-city fares", search, parallel=2)
