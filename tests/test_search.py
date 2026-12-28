import datetime as dt
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from rows import award_row, fare_row

from flights_cli import search
from flights_cli.net.web import Blocked
from flights_cli.query import Filters
from flights_cli.sources import SOURCES
from flights_cli.sources.base import Unreadable

DAY = dt.date(2027, 1, 20)
WEEK = [DAY + dt.timedelta(days=n) for n in range(7)]


def row(src, price, **extra):
    return dict(fare_row(price, **extra), src=src, date="2027-01-20")


def leg(**limits):
    return search.Leg("Outbound", ["SEA"], ["LAX"], [DAY], Filters(**limits), ["gf", "f9"])


def test_one_flight_from_two_sources_becomes_one_row():
    [r] = search.ranked(
        [row("kiwi", 120, flights="AS1", link="k"), row("gf", 100, route="SEA-LAX", link="g")], Filters()
    )
    assert (r["price"], r["src"], r["prices"]) == (100, "gf", "gf:$100 kiwi:$120")
    assert (r["route"], r["flights"], r["links"]) == ("SEA-LAX", "AS1", {"kiwi": "k", "gf": "g"})


def test_a_link_belongs_to_the_cheapest_fare_of_its_source():
    [r] = search.ranked([row("gf", 100, link="for-100"), row("gf", 150, link="for-150")], Filters())
    assert (r["price"], r["links"]) == (100, {"gf": "for-100"})


HKG = {"stops": 1, "route": "LAX-HKG-BKK", "flights": "UA 820+UA 820"}
TPE = {"stops": 1, "route": "LAX-TPE-BKK", "flights": "JX 1+BR 211"}
HIDDEN_STOP = {"route": "LAX-BKK", "flights": "AI 820"}  # HKG, sold by a partner that does not name the stop


@pytest.mark.parametrize(
    "a, b, rows",
    [
        ({"flights": "UA 1"}, {"flights": "WN 2"}, 2),
        ({"flights": "AS 505"}, {"flights": "AS505"}, 1),
        ({"flights": "AC 559"}, {"flights": "NH559"}, 1),
        ({"flights": "NH 5", "codeshares": "UA 7945"}, {"flights": "UA7945"}, 1),
        ({"flights": "NH 5"}, {"flights": ""}, 1),
        (HKG, TPE, 2),
        (HKG, HIDDEN_STOP, 1),
        (
            {"stops": 1, "route": "LAX-HND-BKK", "flights": "JL 61+JL 707"},
            {"stops": 1, "route": "LAX-HND-BKK", "flights": "AS 7311+AS 7339"},
            1,
        ),
        (
            {"stops": 1, "route": "SMF-DFW-TPA", "flights": "AA 1544+AA 2322"},
            {"stops": 2, "route": "SMF-LAX-DFW-TPA", "flights": "AA 1426+AA 1713+AA 2322"},
            2,
        ),
    ],
)
def test_equal_times_are_one_flight_only_when_nothing_shows_two(a, b, rows):
    for first, second in ((a, b), (b, a)):
        assert len(search.ranked([row("gf", 49, **first), row("sky", 69, **second)], Filters())) == rows


def test_a_false_nonstop_gets_the_stop_that_another_source_shows():
    rows = [row("gf", 3842, **TPE), row("sky", 400, **HIDDEN_STOP), row("gf", 505, **HKG)]
    shown = [(r["flights"], r["route"], r["stops"], r["prices"]) for r in search.ranked(rows, Filters())]
    assert shown == [
        ("AI 820", "LAX-HKG-BKK", 1, "sky:$400 gf:$505"),
        ("JX 1+BR 211", "LAX-TPE-BKK", 1, "gf:$3842"),
    ]
    assert search.ranked(rows, Filters(max_stops=0, max_price=450)) == []


def test_a_note_names_the_source_of_its_fare():
    rows = [
        row("gf", 300),
        row("kiwi", 340, note="self-transfer"),
        row("sky", 350),
        row("sky", 360, note="self-transfer"),  # not the fare that the row shows for sky
    ]
    [r] = search.ranked(rows, Filters())
    assert (r["prices"], r["notes"]) == ("gf:$300 kiwi:$340 sky:$350", "kiwi: self-transfer")


def test_hidden_city_fare_ranks_only_on_request():
    rows = [row("sky", 60, hidden_city=True), row("gf", 100), row("sky", 40, dep="09:00", hidden_city=True)]
    [r] = search.ranked(rows, Filters())
    assert (r["price"], r["prices"], r["notes"]) == (100, "sky*:$60 gf:$100", "hidden-city $60")
    assert [r["price"] for r in search.ranked(rows, Filters(hidden_city=True))] == [40, 60]


def test_ranked_drops_unsold_and_expensive_fares():
    rows = [row("f9", None), row("gf", 300, dep="09:00"), row("gf", 200, dep="10:00")]
    assert [r["price"] for r in search.ranked(rows, Filters(max_price=250))] == [200]


@pytest.mark.parametrize(
    "out, back, total",
    [
        ({"SEA-LAS": 40, "SEA-DEN": 120}, {"LAS-SEA": 130, "DEN-SEA": 45}, 165),
        ({"SEA-JFK": 100}, {"EWR-SEA": 50, "BOS-SEA": 10}, 150),
        ({"SEA-LAX": 100, "PDX-LAX": 60}, {"LAX-PAE": 70, "LAX-PDX": 120}, 170),
        ({"SEA-LAS": 40}, {"DEN-SEA": 45}, None),
    ],
)
def test_a_pair_joins_the_same_two_metro_areas(out, back, total):
    def fares(prices, day):
        return [row("gf", price, from_=trip[:3], to=trip[4:], day=day) for trip, price in prices.items()]

    pair = search.cheapest_pair(fares(out, "2027-01-20"), fares(back, "2027-01-23"))
    assert (pair and pair[0]["price"] + pair[1]["price"]) == total


def test_an_award_carries_the_cash_fare_and_value_of_its_flight():
    [r] = search.ranked_awards([award_row("AA", 12500), award_row("AA", 15000)], [row("gf", 130.6)], leg())
    assert (r["miles"], r["cash"], r["cpp"]) == (12500, 130.6, 1.0)


@pytest.mark.parametrize(
    "award, cash",
    [("WN2", 69), ("UA1", 49), ("NH5", 90), ("DL3", None)],
)
def test_awards_take_the_cash_fare_of_their_own_flight(award, cash):
    fares = [
        row("gf", 49, flights="UA 1"),
        row("gf", 69, flights="WN 2"),
        row("gf", 95, flights="NH 5", codeshares="UA 7945"),
        row("sky", 90, flights="UA 7945"),
    ]
    [r] = search.ranked_awards([award_row("AA", 12500) | {"flights": award}], search.ranked(fares, Filters()), leg())
    assert r["cash"] == cash


@pytest.mark.parametrize("limits, expected", [({}, [8000, 9000]), ({"max_miles": 8000}, [8000])])
def test_a_live_award_replaces_the_cached_one(limits, expected):
    cached = [award_row("AS", 7500) | {"flights": "AS1+AS2"}, award_row("AA", 8000)]
    live = award_row("AS", 9000) | {"flights": "AS 1+AS 2", "src": "as"}
    assert [r["miles"] for r in search.ranked_awards([*cached, live], [], leg(**limits))] == expected


@pytest.mark.parametrize(
    "limits, expected",
    [
        ({}, ["AA", "UA"]),
        ({"programs": ("UA",)}, ["UA"]),
        ({"max_miles": 13000}, ["AA"]),
        ({"cabin": "business"}, ["DL", "DL"]),
        ({"airlines": ("DL",)}, []),
    ],
)
def test_award_filters(limits, expected):
    rows = [
        award_row("AA", 12500, "Main Basic"),
        award_row("AA", 14000, "Main"),
        award_row("UA", 15000),
        award_row("DL", 20000, "Economy/Business"),
        award_row("DL", 50000, "Business/Business"),
        award_row("DL", 60000, "Business/Business"),
    ]
    assert [r["prog"] for r in search.ranked_awards(rows, [], leg(**limits))] == expected


@pytest.mark.parametrize(
    "limits, used",
    [
        ({}, ["gf", "f9"]),
        ({"airlines": ("AS",)}, ["gf"]),
        ({"airlines": ("AS", "F9")}, ["gf", "f9"]),
        ({"cabin": "business"}, ["gf"]),
    ],
)
def test_an_airline_site_is_called_only_for_its_own_flights(limits, used):
    assert [s for s, *_ in leg(**limits).jobs()] == used


def test_a_deep_source_searches_each_pair_of_metros_once(monkeypatch):
    monkeypatch.setattr(search, "call_source", lambda *_: [])
    trip = replace(leg(), origins=["SEA", "PAE"], dests=["SNA", "LAX", "SEA"], sources=["lfg"])
    with ThreadPoolExecutor() as pool:
        trip.start_background(pool)
    assert [(o, d) for _, o, d, *_ in trip.deep] == [("SEA", "SNA"), ("PAE", "SNA"), ("PAE", "SEA")]


def test_a_slow_source_does_not_hold_up_another(monkeypatch):
    answered, last = [], threading.Event()

    def quick(*_):
        answered.append(1)
        if len(answered) == len(WEEK):
            last.set()
        return []

    def slow(*_):
        assert last.wait(2), "the quick source is still waiting"
        return []

    monkeypatch.setitem(SOURCES, "sky", replace(SOURCES["sky"], search=slow))
    monkeypatch.setitem(SOURCES, "gf", replace(SOURCES["gf"], search=quick))
    assert search.run(replace(leg(), days=WEEK, sources=["sky", "gf"]), workers=4)[1] == []


def only_miles(monkeypatch, miles):
    """Make `miles` the miles search of f9, and leave the other sources without one."""
    for name, source in list(SOURCES.items()):
        monkeypatch.setitem(SOURCES, name, replace(source, miles=miles if name == "f9" else None))


@pytest.mark.parametrize("points, workers, most", [(False, 2, 2), (True, 99, SOURCES["f9"].parallel)])
def test_the_calls_to_a_source_stay_within_its_limit(monkeypatch, points, workers, most):
    turns = threading.Semaphore(most)

    def call(*_):
        assert turns.acquire(blocking=False), "one call too many at once"
        time.sleep(0.01)  # the other threads get time to call
        turns.release()
        return []

    only_miles(monkeypatch, call)
    monkeypatch.setitem(SOURCES, "f9", replace(SOURCES["f9"], search=call))
    trip = replace(leg(), days=WEEK, sources=["f9"], points=points)
    trip.start_background(None)
    assert search.run(trip, workers)[1] + trip.award_results()[1] == []


def test_source_time_leaves_out_the_wait_for_a_turn(clock, monkeypatch):
    turn = MagicMock()  # a semaphore that is free after 60 s
    turn.__enter__.side_effect = lambda: clock.sleep(60)
    monkeypatch.setattr(search, "time", SimpleNamespace(time=clock.monotonic))
    monkeypatch.setitem(search._SEM, "gf", turn)
    monkeypatch.setitem(SOURCES, "gf", replace(SOURCES["gf"], search=lambda *_: clock.sleep(1) or []))
    assert search.run(replace(leg(), days=WEEK, sources=["gf"]), workers=1)[2] == {"gf": 1}


def test_points_search_the_miles_of_each_pair_and_day(monkeypatch):
    def miles(origin, dest, day, filters):
        found = [award_row("F9", 5000) | {"to": dest, "date": day.isoformat()}]
        if day == DAY:
            raise Unreadable("one is unreadable", found) if dest == "LAX" else RuntimeError("site is down")
        return found

    only_miles(monkeypatch, miles)
    trip = replace(leg(), dests=["LAX", "ONT"], days=WEEK[:2], sources=[], points=True)
    trip.start_background(None)
    rows, errors = trip.award_results()
    assert [(r["to"], r["date"]) for r in rows] == [("LAX", "2027-01-20"), ("LAX", "2027-01-21"), ("ONT", "2027-01-21")]
    assert errors == [
        "f9 SEA-LAX,ONT: SEA-LAX 2027-01-20: one is unreadable",
        "f9 SEA-LAX,ONT: SEA-ONT 2027-01-20: site is down",
    ]


@pytest.mark.parametrize("points, airlines", [(False, ()), (True, ("AS",))])
def test_miles_need_points_and_a_trip_that_the_source_serves(monkeypatch, points, airlines):
    only_miles(monkeypatch, lambda *_: [])
    trip = replace(leg(airlines=airlines), sources=[], points=points)
    trip.start_background(None)
    assert trip.awards == []


def test_awards_start_while_deep_searches_fill_the_pool(monkeypatch):
    release = threading.Event()
    monkeypatch.setitem(SOURCES, "lfg", replace(SOURCES["lfg"], search=lambda *_: release.wait(10) and []))
    monkeypatch.setitem(SOURCES, "pts", replace(SOURCES["pts"], search=lambda *_: ([], [])))
    trip = replace(leg(), sources=["lfg", "pts"])
    with ThreadPoolExecutor(1) as pool:
        trip.start_background(pool)
        [(_, award)] = trip.awards
        try:
            assert award.result(timeout=2) == ([], [])
        finally:
            release.set()


def test_a_source_that_blocks_three_times_is_skipped(monkeypatch):
    calls = []

    def blocked(*args):
        calls.append(args)
        raise Blocked("HTTP 403")

    monkeypatch.setitem(SOURCES, "gf", replace(SOURCES["gf"], search=blocked))
    monkeypatch.setattr(search, "_BLOCKS", {})
    rows, errors, _ = search.run(replace(leg(), days=WEEK[:5], sources=["gf"]), workers=1)
    assert (rows, len(calls), sum("skipped" in e for e in errors)) == ([], 3, 2)
