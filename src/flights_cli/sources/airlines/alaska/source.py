"""Alaska (AS) fares from alaskaair.com, with the partner flights that it sells.

Reads the JSON form of the results page. Its first line describes the page, and each later line is a part that
SvelteKit streams, as a table of values where lists and objects hold the indexes of their items. The site takes no
limit on stops, times or price, and an answer holds at most 45 flights, or 35 with prices in points.
With ShoppingMethod=onlineaward, atmosPoints holds the price in points and grandTotal the taxes. Without it, atmosPoints
is null.
"""

from functools import partial
from urllib.parse import urlencode

from ....net.proxy import Route
from ....net.web import WebError, failure, fetch_through, read_json, retry
from ...base import Source, award, fare, parse_rows, route_of

URL = "https://www.alaskaair.com/search/results"
# Alaska sells its domestic first class as the cabin above economy, so a business search includes it.
CABINS = {
    "economy": {"COACH"},
    "premium": {"PREMIUM-COACH"},
    "business": {"BUSINESS", "FIRST"},
    "first": {"FIRST"},
}
NAMES = {"COACH": "Economy", "PREMIUM-COACH": "Premium Economy", "BUSINESS": "Business", "FIRST": "First"}


def _table(route, query):
    """The streamed part that holds the flights."""
    text = fetch_through(route, f"{URL}/__data.json?{query}")[1]
    page, *parts = [read_json(line) for line in text.split("\n") if line]
    if page.get("type") == "redirect":
        raise WebError("alaskaair.com does not know an airport, or does not sell this date yet")
    for part in parts:
        table = part.get("data")
        if table and isinstance(table[0], dict) and "rows" in table[0]:
            return table
    raise failure("the answer has no list of flights")


def _value(table, i):
    """The value at index i. A negative index stands for a constant such as undefined."""
    if i < 0:
        return None
    v = table[i]
    if isinstance(v, dict):
        return {k: _value(table, x) for k, x in v.items()}
    return [_value(table, x) for x in v] if isinstance(v, list) else v


def _note(best, fares):
    """The cabin of each flight when they differ, and the Main price beside a Saver fare."""
    notes = ["/".join(best["cabins"]).lower()] if best["mixedCabin"] else []
    if best is fares.get("SAVER"):
        notes.append("Saver" + (f" (Main ${fares['MAIN']['grandTotal']:.0f})" if "MAIN" in fares else ""))
    return ", ".join(notes)


def _row(flight, filters, link, points):
    segments, fares = flight["segments"], flight["solutions"]
    carriers = [s["publishingCarrier"] for s in segments]
    if filters.airlines and any(c["carrierCode"] not in filters.airlines for c in carriers):
        return None
    longest = max(range(len(segments)), key=lambda i: segments[i]["duration"])
    in_cabin = [f for f in fares.values() if f["cabins"][longest] in CABINS[filters.cabin]]
    if not in_cabin:
        return None
    best = min(in_cabin, key=lambda f: (f["atmosPoints"] or 0, f["grandTotal"]))
    # A segment is one flight number. Its performance lists each hop, also the stops where the plane continues.
    hops = [(h["origin"]["airport"], h["destination"]["airport"]) for s in segments for h in s["performance"]]
    trip = fare(
        price=best["grandTotal"],
        airline=", ".join(dict.fromkeys(c["carrierFullName"] for c in carriers)),
        flights="+".join(f"{c['carrierCode']} {c['flightNumber']}" for c in carriers),
        from_=segments[0]["departureStation"],
        to=segments[-1]["arrivalStation"],
        route=route_of(hops),
        stops=len(hops) - 1,
        dep=segments[0]["departureTime"],
        arr=segments[-1]["arrivalTime"],
        note=_note(best, fares),
        link=link,
    )
    if not points:
        return trip
    cabins = [NAMES[c] for c in best["cabins"]]
    return award(trip, "AS", best["atmosPoints"], best["grandTotal"], best["seatsRemaining"], cabins)


def search(origin, dest, day, filters, points=False):
    query = {"A": 1, "C": 0, "L": 0, "O": origin, "D": dest, "OD": day.isoformat(), "RT": "false"}
    query = urlencode(query | ({"ShoppingMethod": "onlineaward"} if points else {}))
    route = Route()
    table = retry("as", lambda: _table(route, query))
    return parse_rows(table[table[0]["rows"]], lambda i: _row(_value(table, i), filters, f"{URL}?{query}", points))


SOURCE = Source(
    "as",
    "alaskaair.com, Saver and Main fares, and points with --points",
    search,
    miles=partial(search, points=True),
    parallel=4,
    carrier="AS",
)
