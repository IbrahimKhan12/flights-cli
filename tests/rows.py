"""Rows for one SEA-LAX flight, on 2027-01-20 unless a test sets the day."""

from flights_cli.sources.base import fare


def fare_row(price, to="LAX", dep="08:00", day="2027-01-20", from_="SEA", stops=0, **extra):
    return fare(
        price=price,
        airline="Alaska",
        from_=from_,
        to=to,
        dep=f"{day}T{dep}:00",
        arr=f"{day}T12:00:00",
        stops=stops,
        **extra,
    )


def award_row(prog, miles, cabin="Economy", tax=5.6):
    return {
        "prog": prog,
        "miles": miles,
        "tax": tax,
        "seats": 1,
        "flights": "AS1",
        "from_": "SEA",
        "to": "LAX",
        "route": "SEA-LAX",
        "date": "2027-01-20",
        "dep": "2027-01-20T08:00:00",
        "arr": "2027-01-20T12:00:00",
        "stops": 0,
        "cabin": cabin,
        "seen": "2027-01-01",
        "src": "pts",
    }
