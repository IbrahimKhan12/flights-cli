"""Frontier award seats, for the Basic fare.

With prices in miles, the fare page holds the miles in standardFare and the taxes in milesFare. It needs no login.
"""

import re

from ...base import award


def row(f, trip):
    """The award row of a flight on the page. `trip` is its fare row."""
    if f["isMonetary"]:
        raise ValueError("the price is in dollars, not miles")
    if f["standardFare"] <= 0:  # listed, but without a seat for miles
        return None
    seats = re.match(r"\d+", f.get("milesFareFareSeatsRemaining") or "")  # '1 Seat Left!'
    return award(trip, "F9", f["standardFare"], f["milesFare"], seats and seats[0], ["Economy"] * len(f["legs"]))
