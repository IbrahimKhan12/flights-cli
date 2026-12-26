"""Kiwi.com's public MCP server."""

import math

from ...net import mcp
from ...net.web import retry
from ..base import IATA_CABINS, Source, fare, parse_rows, route_of

URL = "https://mcp.kiwi.com"


def _last_hour(clock):
    """Kiwi reads hour 20 as 20:00, so 20:30 needs 21. After 23:00 no hour is late enough: None."""
    hour = int(clock[:2]) + (clock[3:] > "00")
    return hour if hour < 24 else None


def search(origin, dest, day, filters):
    args = {
        "flyFrom": origin,
        "flyTo": dest,
        "departureDate": day.strftime("%d/%m/%Y"),
        "currency": "USD",
        "sort": "price",
        "cabinClass": IATA_CABINS[filters.cabin],
    }
    # The answer holds about 15 fares, so a limit that is not sent costs flights.
    limits = {
        "max_sector_stopovers": filters.max_stops,
        "select_airlines": ",".join(filters.airlines) or None,
        "dtime_from": int(filters.after[:2]) if filters.after else None,
        "dtime_to": _last_hour(filters.before) if filters.before else None,
        "atime_to": _last_hour(filters.arrive_by) if filters.arrive_by else None,
        "price_to": math.ceil(filters.max_price) if filters.max_price else None,
    }
    args |= {name: limit for name, limit in limits.items() if limit is not None}
    return parse_rows(retry("kiwi", lambda: mcp.call(URL, "search-flight", args, "itineraries")), _row)


def _row(it):
    segs = it["outbound"]["segments"]
    # The id lists 'ticket_flight' for each segment. Without it, two carriers almost always mean two tickets.
    tickets = [part.split("_")[0] for part in (it.get("id") or "").split("|")]
    if len(tickets) != len(segs):
        tickets = [s.get("carrier") for s in segs]
    return fare(
        price=it.get("price"),
        airline=", ".join(dict.fromkeys(s.get("carrierName") or s.get("carrier") for s in segs)),
        flights="+".join(s.get("flightNumber") or "" for s in segs),
        from_=segs[0]["from"],
        to=segs[-1]["to"],
        route=route_of([(s["from"], s["to"]) for s in segs]),
        stops=len(segs) - 1,
        dep=segs[0]["departureTime"],
        arr=segs[-1]["arrivalTime"],
        note="self-transfer" if len(set(tickets)) > 1 else "",
        link=it.get("bookingUrl"),
    )


SOURCE = Source("kiwi", "Kiwi.com, with self-transfer itineraries on separate tickets", search, parallel=3)
