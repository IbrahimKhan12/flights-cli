import datetime as dt
import re

import pytest

from flights_cli import query
from flights_cli.query import Filters, airports, dates, matches


def test_airports_expand_groups_in_order_without_repeats(monkeypatch):
    monkeypatch.setenv("FLIGHTS_GROUPS", "home:sea,pae; HUBS:LAS")
    assert airports("lga, NYC,LGA") == ["LGA", "JFK", "EWR"]
    assert airports("HOME/HUBS") == ["SEA", "PAE", "LAS"]


@pytest.mark.parametrize(
    "groups, spec, expected",
    [
        ("WEST:[BAY SEA]", "WEST", ["SFO", "OAK", "SJC", "SEA"]),
        ("ALL:[HOME HUBS] HOME:[SEA] HUBS:[LAS CHI]", "ALL", ["SEA", "LAS", "ORD", "MDW"]),
        ("SEA:[SEA PAE]", "SEA", ["SEA", "PAE"]),  # a group with the name of its first airport
        ("BAY:[BAY SMF]", "BAY", ["SFO", "OAK", "SJC", "SMF"]),  # a built-in group with one more airport
    ],
)
def test_a_group_can_hold_other_groups(groups, spec, expected, monkeypatch):
    monkeypatch.setenv("FLIGHTS_GROUPS", groups)
    assert airports(spec) == expected


@pytest.mark.parametrize(
    "groups, spec, message",
    [
        ("", "SEA,SOCLA", "'SOCLA' is not a 3-letter airport code or a group"),
        ("HOME:[SEA PAE", "HOME", "'[SEA' is not a 3-letter airport code"),  # no closing bracket
        ("HOME:[HUBS SEA] HUBS:[HOME LAS]", "HOME", "group HOME contains itself"),
    ],
)
def test_bad_airports_are_refused(groups, spec, message, monkeypatch):
    monkeypatch.setenv("FLIGHTS_GROUPS", groups)
    with pytest.raises(ValueError, match=re.escape(message)):
        airports(spec)


@pytest.mark.parametrize(
    "spec, expected",
    [
        ("2027-01-05", ["2027-01-05"]),
        ("12/24", ["2026-12-24"]),
        ("12/23", ["2027-12-23"]),  # already past, so next year
        ("12/31..1/2", ["2026-12-31", "2027-01-01", "2027-01-02"]),
        ("+2,today,tomorrow,+2", ["2026-12-24", "2026-12-25", "2026-12-26"]),
        ("2/29", ["2028-02-29"]),  # the next leap year
        ("1/5/2027", ["2027-01-05"]),
    ],
)
def test_dates(spec, expected):
    assert [d.isoformat() for d in dates(spec)] == expected


@pytest.mark.parametrize(
    "spec, message",
    [
        ("1/5,12/20..12/28", "ends on 2026-12-28, before it starts on 2027-12-20"),
        ("12/27..12/20", "'12/27..12/20' is 359 days, from 2026-12-27 to 2027-12-20"),
        ("2026-12-23", "2026-12-23 is in the past"),
        ("2026-12-20..2026-12-28", "2026-12-20 is in the past"),
        ("friday", "'friday' is not a date. Use M/D"),
        ("1/20-1/27", "'1/20-1/27' is not a date. Use M/D"),
        ("2/30", "'2/30' is not a date. Use M/D"),
        ("1/20..", "'' is not a date. Use M/D"),
    ],
)
def test_bad_dates_are_refused(spec, message):
    with pytest.raises(ValueError, match=re.escape(message)):
        dates(spec)


def test_a_day_is_past_only_when_it_has_ended_everywhere(monkeypatch):
    in_tokyo = dt.datetime(2027, 1, 20, 10, tzinfo=dt.timezone(dt.timedelta(hours=9)))  # 17:00 on 1/19 in Los Angeles
    monkeypatch.setattr(query, "now", lambda: in_tokyo)
    assert dates("2027-01-19,today") == [dt.date(2027, 1, 19), dt.date(2027, 1, 20)]
    with pytest.raises(ValueError, match="2027-01-18 is in the past"):
        dates("2027-01-18")


@pytest.mark.parametrize(
    "limits, passes",
    [
        ({"max_stops": 0}, False),
        ({"max_stops": 1}, True),
        ({"after": "17:30", "before": "17:30"}, True),
        ({"after": "17:31"}, False),
        ({"before": "17:29"}, False),
        ({"arrive_by": "23:59"}, False),  # it lands the next day
    ],
)
def test_matches(limits, passes):
    overnight = {"stops": 1, "dep": "2027-01-20T17:30:00", "arr": "2027-01-21T00:13:00"}
    assert matches(overnight, Filters(**limits)) is passes


@pytest.mark.parametrize("arrive_by, passes", [("19:05", True), ("19:04", False)])
def test_arrive_by_on_the_departure_day(arrive_by, passes):
    same_day = {"stops": 0, "dep": "2027-01-20T17:30:00", "arr": "2027-01-20T19:05:00"}
    assert matches(same_day, Filters(arrive_by=arrive_by)) is passes
