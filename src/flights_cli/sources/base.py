"""The interface every source implements.

Each source is a folder with a source.py that defines SOURCE = Source(...). The registry
finds it, and it gets a --src name, a line in --help and a place in the results.

Import heavy packages inside `search`, so --help and other sources stay fast.
"""

import datetime as dt
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from .. import query
from ..query import CABINS

FARE = "fare"  # search(origin, dest, day, filters) -> [fare(...)], once per airport pair and date
DEEP = "deep"  # same signature, but slow: once per date and pair of metros, in the background
AWARD = "award"  # search(origins, dests, start, end) -> ([award row], [warning]), once per leg
# An award row has the keys of the dict that `award` builds.


IATA_CABINS = {"economy": "M", "premium": "W", "business": "C", "first": "F"}


@dataclass(frozen=True)
class Source:
    name: str  # --src name and the label in the By source column
    about: str  # one line for --help
    search: Callable
    kind: str = FARE  # FARE, DEEP or AWARD: sets the signature of search
    miles: Callable | None = None  # called like a FARE search by --points -> [award row]
    parallel: int = 1  # most calls in flight at once
    cabins: tuple = CABINS  # a search in another cabin skips this source
    carrier: str = ""  # IATA code when this is one airline's own site
    setup: Callable[[], str] = lambda: ""  # '' when ready, else what the user must do first

    def serves(self, filters):
        return filters.cabin in self.cabins and (
            not self.carrier or not filters.airlines or self.carrier in filters.airlines
        )


def local_time(text):
    """'2027-01-20 08:00:00-08:00' -> '2027-01-20T08:00:00'. A text without a time raises ValueError."""
    return dt.datetime.strptime(text[:16].replace(" ", "T"), "%Y-%m-%dT%H:%M").isoformat()


def route_of(legs):
    """The route of the (from, to) airports of each flight. 'SEA-SFO/OAK-LAX' lands at SFO and leaves from OAK."""
    stops = [lands if lands == leaves else f"{lands}/{leaves}" for (_, lands), (leaves, _) in pairwise(legs)]
    return "-".join([legs[0][0], *stops, legs[-1][1]])


def fare(
    *,
    price,
    airline,
    from_,
    to,
    dep,
    arr,
    stops,
    route="",
    flights="",
    codeshares="",
    note="",
    link=None,
    hidden_city=False,
):
    """One itinerary for one adult in USD. dep and arr are local times for `local_time`.
    route comes from `route_of`, and flights is 'AS 619+AS 303'.
    codeshares holds other numbers that partners sell the same flights under, in the form of flights.
    price is None when the flight exists but is not for sale."""
    return {
        "price": None if price is None else float(price),
        "airline": airline,
        "from_": from_,
        "to": to,
        "dep": local_time(dep),  # a bad time must fail here, where it costs only this row
        "arr": local_time(arr),
        "stops": int(stops),
        "route": route,
        "flights": flights,
        "codeshares": codeshares,
        "note": note,
        "link": link,
        "hidden_city": hidden_city,
    }


def award(trip, prog, miles, tax, seats, cabins):
    """The award row, live today, of the flight in the fare row `trip`. cabins has a name for each segment."""
    return {
        "prog": prog,
        "miles": int(miles),
        "tax": float(tax),
        "seats": int(seats or 0),
        **{k: trip[k] for k in ("flights", "from_", "to", "route", "dep", "arr", "stops")},
        "date": trip["dep"][:10],
        "cabin": "/".join(cabins),
        "seen": query.now().date().isoformat(),
    }


class Unreadable(RuntimeError):
    """Some rows of an answer could not be read. `rows` holds the others."""

    def __init__(self, msg, rows):
        super().__init__(msg)
        self.rows = rows


def parse_rows(items, parse):
    """parse(item) of each item, without the None results. Raises Unreadable when any item fails."""
    rows, errors = [], []
    for item in items:
        try:
            rows.append(parse(item))
        except Exception as e:  # noqa: BLE001, PERF203  a site can change any field of one item
            errors.append(f"{type(e).__name__}: {e}")
    rows = [r for r in rows if r is not None]
    if errors:
        raise Unreadable(f"could not read {len(errors)} of {len(items)} flights ({errors[0]})", rows)
    return rows
