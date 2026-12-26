"""Google Flights through the fast-flights package."""

import math

from ...net.proxy import Route
from ...net.web import LIMITED_S, Blocked, WebError, retry, through
from ...query import Filters
from ..base import Source, fare, parse_rows, route_of

SEATS = {"economy": "economy", "premium": "premium-economy", "business": "business", "first": "first"}


def _query(origin, dest, day, filters):
    from . import patched as ff

    def hour(clock):  # Google counts 20:59 as hour 20
        return int(clock[:2]) if clock else None

    leg = ff.FlightQuery(
        date=day.isoformat(),
        from_airport=origin,
        to_airport=dest,
        max_stops=filters.max_stops,
        airlines=list(filters.airlines),
        earliest_departure_hour=hour(filters.after),
        latest_departure_hour=hour(filters.before),
        latest_arrival_hour=hour(filters.arrive_by),
    )
    return ff.create_query(
        flights=[leg],
        trip="one-way",
        seat=SEATS[filters.cabin],
        currency="USD",
        language="en",
        passengers=ff.Passengers(adults=1),
        max_price=math.ceil(filters.max_price) if filters.max_price else None,
    )


def _fetch(query):
    """Raw itineraries for one query. A bot check or an error moves to the next exit."""
    from . import patched as ff

    route = Route()

    def page(px):
        try:
            return ff.get_flights(query, proxy=px)
        except ff.BotChallenge as e:
            raise Blocked(f"BotChallenge: {e}", wait=LIMITED_S) from None
        except Exception as e:  # noqa: BLE001  "no flights found; received error" is usually throttling
            raise WebError(str(e), wait=2) from None

    return retry("gf", lambda: through(route, page))


def _iso(t):
    return "{:04d}-{:02d}-{:02d}T{:02d}:{:02d}:00".format(*t.date, *t.time)


def _row(raw, link):
    from . import patched as ff

    x = ff.itinerary(raw)
    if not x:
        return None
    s, legs = x.flights, raw[0][2]
    return fare(
        price=x.price,
        airline=", ".join(dict.fromkeys(x.airlines)),
        from_=s[0].from_airport.code,
        to=s[-1].to_airport.code,
        route=route_of([(leg.from_airport.code, leg.to_airport.code) for leg in s]),
        flights="+".join(f"{leg[22][0]} {leg[22][1]}" for leg in legs if leg[22]),
        codeshares="+".join(f"{code} {number}" for leg in legs for code, number, *_ in leg[15] or []),
        stops=len(s) - 1,
        dep=_iso(s[0].departure),
        arr=_iso(s[-1].arrival),
        link=link,
    )


def search(origin, dest, day, filters):
    link = _query(origin, dest, day, Filters(cabin=filters.cabin, airlines=filters.airlines)).url()
    found = _fetch(_query(origin, dest, day, filters))
    return parse_rows(found, lambda raw: _row(raw, link))


# Google throttles bursts.
SOURCE = Source("gf", "Google Flights, all airlines", search, parallel=3)
