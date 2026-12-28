"""Frontier award seats, for the Basic fare.

With prices in miles, the fare page holds the miles in standardFare and the taxes in milesFare. It needs no login.
"""

import re

from .... import query


def row(f, trip):
    """The award row of a flight on the page. `trip` is its fare row."""
    if f["isMonetary"]:
        raise ValueError("the price is in dollars, not miles")
    if f["standardFare"] <= 0:  # listed, but without a seat for miles
        return None
    seats = re.match(r"\d+", f.get("milesFareFareSeatsRemaining") or "")  # '1 Seat Left!'
    return {
        "prog": "F9",
        "miles": int(f["standardFare"]),
        "tax": float(f["milesFare"]),
        "seats": int(seats[0]) if seats else 0,
        **{k: trip[k] for k in ("flights", "from_", "to", "route", "dep", "arr", "stops")},
        "date": trip["dep"][:10],
        "cabin": "/".join(["Economy"] * len(f["legs"])),
        "seen": query.now().date().isoformat(),
    }
