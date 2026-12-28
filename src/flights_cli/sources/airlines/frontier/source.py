"""Frontier (F9) fares from flyfrontier.com.

Reads the FlightData JSON embedded in booking.flyfrontier.com/Flight/InternalSelect with a
Chrome TLS fingerprint (primp). Logged out: GoWild shows when inventory is loaded (opens local
midnight the day before departure); early-booking GoWild prices also show.
"""

import html
import json
import queue
import re
import threading

from ....net.proxy import exits
from ....net.web import exits_failed, failure, retry
from ...base import Source, fare, parse_rows, route_of
from . import miles

HEDGE_S = 4  # an exit silent this long gets the next exit racing it
TIMEOUT_S = 25


def url(o, d, day, pay="mon"):
    """booking.flyfrontier.com fare page for one route and day, with prices in dollars ("mon") or miles ("loy")."""
    return (
        f"https://booking.flyfrontier.com/Flight/InternalSelect?o1={o}&d1={d}"
        f"&dd1={day.strftime('%b')}%20{day.day},%20{day.year}&ADT=1&{pay}=true"
    )


def _fetch(link):
    """The fare page at `link`. Exits are tried in order, and a slow one is raced by the
    next. Daemon threads: a stalled exit never holds up the answer or the process exit."""
    import primp

    waiting, answers, running, errors = exits(), queue.Queue(), 0, {}

    def worker(px):
        try:
            r = primp.Client(impersonate="chrome", proxy=px, timeout=TIMEOUT_S, follow_redirects=True).get(link)
            answers.put((px, r.status_code, r.text, None))
        except BaseException as e:  # noqa: BLE001  without an answer _fetch waits forever, also after a Rust panic
            answers.put((px, None, "", f"{type(e).__name__}: {e}"))

    while waiting or running:
        if waiting:
            threading.Thread(target=worker, args=(waiting.pop(0),), daemon=True).start()
            running += 1
        try:
            px, code, h, err = answers.get(timeout=HEDGE_S)
        except queue.Empty:
            continue
        running -= 1
        if code == 200 and "FlightData = '" in h:
            return h
        no_data = " (no FlightData: a bot wall or a new page format)" if code == 200 else ""
        errors[px] = failure(err or f"HTTP {code}, {len(h)} bytes{no_data}", code)
    raise exits_failed(errors)


def _fare(f, name):
    """A fare Frontier will sell: positive amount and a fare key. A flight it lists
    but cannot sell carries -1.0 in every fare field and empty keys."""
    v = f.get(name) or 0
    return v if v > 0 and f.get(name + "Key") else None


def _note(f, standard):
    """Member prices: Discount Den when it differs from the standard fare, and GoWild
    with Frontier's low-seat warning ('1 Seat Left!')."""
    den, gowild, seats = _fare(f, "discountDenFare"), _fare(f, "goWildFare"), f.get("goWildFareSeatsRemaining")
    notes = [f"Discount Den ${den:.0f}"] if den and den != standard else []
    if gowild:
        notes.append(f"GoWild ${gowild:.0f}" + (f" ({seats.rstrip('!').lower()})" if seats else ""))
    return ", ".join(notes)


def _read(link, row):
    """row(flight) of each outbound flight on the fare page at `link`."""
    h = retry("f9", lambda: _fetch(link))
    m = re.search(r"FlightData = '(.*?)';\s*\n", h, re.DOTALL)
    data = json.loads(html.unescape(m.group(1))) if m else {}
    if "journeys" not in data:
        raise RuntimeError("the FlightData on the page has a new format")
    # journeys is null for a route that Frontier does not fly, and flights is null for a day without one.
    outbound = [j for j in data["journeys"] or [] if not j.get("isReturnTrip")]
    return parse_rows([f for j in outbound for f in j["flights"] or []], row)


def _row(f, link):
    legs = f["legs"]
    standard = _fare(f, "standardFare")
    return fare(
        price=standard,
        airline="Frontier",
        flights="+".join(f"F9 {leg['flightNumber']}" for leg in legs),
        from_=legs[0]["departureStation"],
        to=legs[-1]["arrivalStation"],
        route=route_of([(leg["departureStation"], leg["arrivalStation"]) for leg in legs]),
        stops=len(legs) - 1,
        dep=legs[0]["departureDate"],
        arr=legs[-1]["arrivalDate"],
        link=link,
        note=_note(f, standard),
    )


def search(origin, dest, day, filters):
    link = url(origin, dest, day)
    return _read(link, lambda f: _row(f, link))


def search_miles(origin, dest, day, filters):
    return _read(url(origin, dest, day, pay="loy"), lambda f: miles.row(f, _row(f, None)))


SOURCE = Source(
    "f9",
    "flyfrontier.com, bare fares (bags extra), and miles with --points",
    search,
    miles=search_miles,
    parallel=6,
    cabins=("economy",),
    carrier="F9",
)
