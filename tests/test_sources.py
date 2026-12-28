import base64
import datetime as dt
import html
import json
import queue
import threading
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from fast_flights.pb.flights_pb2 import Info
from google.protobuf.json_format import MessageToDict

from flights_cli import search, sources
from flights_cli.net.web import Blocked
from flights_cli.query import Filters
from flights_cli.sources.airlines.alaska import source as alaska
from flights_cli.sources.airlines.frontier import source as frontier
from flights_cli.sources.base import Unreadable
from flights_cli.sources.google_flights import source as google_flights
from flights_cli.sources.kiwi import source as kiwi
from flights_cli.sources.letsfg import source as letsfg
from flights_cli.sources.pointsyeah import source as pointsyeah
from flights_cli.sources.skiplagged import source as skiplagged

DAY = dt.date(2027, 1, 20)
FIXTURES = Path(__file__).parent / "fixtures"
GOOGLE_PAGE = (FIXTURES / "google_flights.html").read_text()


def test_a_new_source_folder_registers_itself(tmp_path, monkeypatch):
    folder = tmp_path / "newsource"
    folder.mkdir()
    (folder / "source.py").write_text(
        "from flights_cli.sources.base import Source\nSOURCE = Source('new', 'a new source', print)\n"
    )
    monkeypatch.setattr(sources, "__path__", [*sources.__path__, str(tmp_path)])
    assert sources._discover()["new"].about == "a new source"


def google(monkeypatch, page):
    monkeypatch.setattr("flights_cli.sources.google_flights.patched.fetcher.fetch_flights_html", lambda *a, **k: page)
    return google_flights.search("SEA", "LAX", DAY, Filters())


def test_google_reads_both_result_lists_and_skips_unpriced_flights(monkeypatch):
    rows = google(monkeypatch, GOOGLE_PAGE)
    assert [(r["price"], r["airline"], r["flights"], r["route"], r["stops"], r["dep"], r["arr"]) for r in rows] == [
        (88, "Frontier", "F9 1916+F9 4339", "SEA-DEN-LAX", 1, "2027-01-20T13:33:00", "2027-01-21T00:13:00"),
        (127, "United", "UA 5587+UA 1470", "SEA-SFO-LAX", 1, "2027-01-20T05:00:00", "2027-01-20T13:54:00"),
    ]


def test_google_names_the_partner_flight_numbers(monkeypatch):
    united = '"30 in",null,1,"Boeing 737",null,0,[2027,1,20],[2027,1,20],["UA","1470"'
    assert GOOGLE_PAGE.count(united) == 1
    page = GOOGLE_PAGE.replace(united, united.replace("null", '[["NH","7019",null,"ANA"]]', 1))
    assert [r["codeshares"] for r in google(monkeypatch, page)] == ["", "NH 7019"]


def google_page(payload):
    data = json.dumps(payload)
    return f"<script class=\"ds:1\">AF_initDataCallback({{key: 'ds:1', data:{data}, sideChannel: {{}}}});</script>"


@pytest.mark.parametrize(
    "page",
    [
        "<html><title>captcha</title></html>",
        google_page([[None, None, 0, "id"], [[8, None, None, None, None, None, None, None, [[8, 9, 10, 11, 12]]]]]),
    ],
)
def test_google_refusal_is_waited_out_and_counts_as_a_block(monkeypatch, clock, page):
    with pytest.raises(Blocked, match="BotChallenge"):
        google(monkeypatch, page)
    assert clock.waits == [15, 30, 60]


def test_google_route_without_flights_is_not_an_error(monkeypatch, clock):
    assert google(monkeypatch, google_page([[None, [6]], [["SEA"]], *[None] * 22])) == []
    assert clock.waits == []


def test_google_reads_fares_when_the_alliance_list_is_missing(monkeypatch):
    alliances = '[null,[[["ONEWORLD","Oneworld"]],[["UX","Air Europa"]]]]'
    assert alliances in GOOGLE_PAGE
    assert len(google(monkeypatch, GOOGLE_PAGE.replace(alliances, "[null,null]"))) == 2


def test_google_keeps_the_flights_it_can_read_and_does_not_retry_the_others(monkeypatch, clock):
    date = '"Airbus A321neo",null,0,[2027,1,20]'
    assert GOOGLE_PAGE.count(date) == 1
    with pytest.raises(RuntimeError, match="could not read 1 of 3 flights") as failure:
        google(monkeypatch, GOOGLE_PAGE.replace(date, '"Airbus A321neo",null,0,null'))
    assert ([r["airline"] for r in failure.value.rows], clock.waits) == (["United"], [])


def test_google_reports_a_priced_trip_without_flights(monkeypatch):
    start = GOOGLE_PAGE.index("data:") + len("data:")
    payload, end = json.JSONDecoder().raw_decode(GOOGLE_PAGE, start)
    trips = [k for bucket in payload[2:4] if bucket and bucket[0] for k in bucket[0]]
    trips[0][0][2] = []
    with pytest.raises(RuntimeError, match="could not read 1 of 3 flights") as failure:
        google(monkeypatch, GOOGLE_PAGE[:start] + json.dumps(payload) + GOOGLE_PAGE[end:])
    assert [r["airline"] for r in failure.value.rows] == ["United"]


@pytest.fixture
def mcp_server(serve, monkeypatch):
    """A local MCP server for `source` that gives `results` in turn. Yields the arguments of each call."""

    @contextmanager
    def start(source, *results):
        left, sent = list(results), []

        def reply(path, body, headers):
            sent.append(json.loads(body)["params"]["arguments"])
            return 200, {"id": 1, "result": left.pop(0)}

        with serve(reply) as url:
            monkeypatch.setattr(source, "URL", url)
            yield sent

    return start


def test_kiwi_reads_an_itinerary_and_its_separate_tickets(mcp_server):
    with mcp_server(kiwi, {"structuredContent": json.loads((FIXTURES / "kiwi.json").read_text())}):
        one_ticket, three_tickets, two_airlines = kiwi.search("SEA", "LAX", DAY, Filters())
    assert one_ticket == {
        "price": 95,
        "airline": "Frontier Airlines",
        "from_": "SEA",
        "to": "LAX",
        "dep": "2027-01-20T13:33:00",
        "arr": "2027-01-21T00:13:00",
        "stops": 1,
        "route": "SEA-DEN-LAX",
        "flights": "F91916+F94339",
        "codeshares": "",
        "note": "",
        "link": "https://kiwi.com/u/gqmvhppm2h",
        "hidden_city": False,
    }
    assert (three_tickets["airline"], three_tickets["note"]) == ("Frontier Airlines", "self-transfer")
    assert (two_airlines["airline"], two_airlines["note"]) == ("Air Excursions, Korean Air", "self-transfer")


SKIPLAGGED_ANSWER = json.loads((FIXTURES / "skiplagged.json").read_text())


def test_skiplagged_reads_the_legs_that_the_traveler_takes(mcp_server):
    with mcp_server(skiplagged, {"structuredContent": SKIPLAGGED_ANSWER}):
        united, air_india, starlux, separate, hidden = skiplagged.search("LAX", "BKK", DAY, Filters())
    assert united == {
        "price": 505,
        "airline": "United Airlines",
        "from_": "LAX",
        "to": "BKK",
        "dep": "2027-02-10T22:50:00",
        "arr": "2027-02-12T11:30:00",
        "stops": 1,
        "route": "LAX-HKG-BKK",
        "flights": "UA 820+UA 820",
        "codeshares": "",
        "note": "",
        "link": SKIPLAGGED_ANSWER["flights"][0]["deepLink"],
        "hidden_city": False,
    }
    assert (air_india["flights"], air_india["route"], air_india["stops"]) == ("AI 820", "LAX-BKK", 0)
    assert (starlux["flights"], starlux["route"], starlux["note"]) == ("JX 1+BR 211", "LAX-TPE-BKK", "")
    assert (separate["price"], separate["flights"], separate["note"]) == (789, "BR 15+TG 637", "self-transfer")
    assert (hidden["flights"], hidden["route"], hidden["hidden_city"]) == ("UA 2416+UA 1754", "SEA-SFO-LAX", True)


@pytest.mark.parametrize(
    "source, fixture, leaves, other, route",
    [
        (kiwi, "kiwi.json", '"from": "DEN"', '"from": "COS"', "SEA-DEN/COS-LAX"),
        (skiplagged, "skiplagged.json", "SFO%22%2C%222027-01-20T16", "OAK%22%2C%222027-01-20T16", "SEA-SFO/OAK-LAX"),
    ],
)
def test_the_route_shows_a_change_of_airport(mcp_server, source, fixture, leaves, other, route):
    answer = (FIXTURES / fixture).read_text()
    assert answer.count(leaves) == 1
    with mcp_server(source, {"structuredContent": json.loads(answer.replace(leaves, other))}):
        assert route in [r["route"] for r in source.search("SEA", "LAX", DAY, Filters())]


def test_the_google_route_shows_a_change_of_airport(monkeypatch):
    leaves = 'null,null,null,"DEN"'
    assert GOOGLE_PAGE.count(leaves) == 1
    rows = google(monkeypatch, GOOGLE_PAGE.replace(leaves, 'null,null,null,"COS"'))
    assert rows[0]["route"] == "SEA-DEN/COS-LAX"


EVERY_LIMIT = {
    "cabin": "business",
    "airlines": ("AS", "UA"),
    "max_stops": 1,
    "after": "09:30",
    "before": "20:30",
    "arrive_by": "22:00",
    "max_price": 250.5,
}
KIWI = {"flyFrom": "SEA", "flyTo": "LAX", "departureDate": "20/01/2027", "currency": "USD", "sort": "price"}
SKIPLAGGED = {"origin": "SEA", "destination": "LAX", "departureDate": "2027-01-20", "currency": "USD", "limit": 100}


@pytest.mark.parametrize(
    "source, limits, request_args",
    [
        (
            kiwi,
            EVERY_LIMIT,
            {
                **KIWI,
                "cabinClass": "C",
                "select_airlines": "AS,UA",
                "max_sector_stopovers": 1,
                "dtime_from": 9,
                "dtime_to": 21,  # Kiwi leaves out a 20:30 flight at 20
                "atime_to": 22,
                "price_to": 251,
            },
        ),
        # Kiwi's last hour, 23, leaves out a 23:15 flight.
        (kiwi, {"before": "23:30", "arrive_by": "23:01"}, {**KIWI, "cabinClass": "M"}),
        (
            skiplagged,
            EVERY_LIMIT,
            {
                **SKIPLAGGED,
                "fareClass": "business",
                "preferredAirlines": ["AS", "UA"],
                "maxStops": "one",
                "sort": "price",
                "departureTimeEarliest": 570,
                "departureTimeLatest": 1230,
                "arrivalTimeLatest": 1320,
            },
        ),
        (skiplagged, {"max_stops": 0}, {**SKIPLAGGED, "fareClass": "economy", "maxStops": "one", "sort": "duration"}),
        (skiplagged, {"max_stops": 2}, {**SKIPLAGGED, "fareClass": "economy", "maxStops": "many", "sort": "price"}),
    ],
)
def test_an_mcp_source_sends_every_limit(mcp_server, source, limits, request_args):
    with mcp_server(source, {"structuredContent": {"itineraries": [], "flights": []}}) as sent:
        source.search("SEA", "LAX", DAY, Filters(**limits))
    assert sent == [request_args]


def test_google_sends_every_limit(monkeypatch):
    sent = []

    def fetch(query, **_):
        sent.append(query.params())
        return GOOGLE_PAGE

    monkeypatch.setattr("flights_cli.sources.google_flights.patched.fetcher.fetch_flights_html", fetch)
    google_flights.search("SEA", "LAX", DAY, Filters(**EVERY_LIMIT))
    [params] = sent
    assert (params["hl"], params["curr"]) == ("en", "USD")
    assert MessageToDict(Info.FromString(base64.b64decode(params["tfs"]))) == {
        "data": [
            {
                "date": "2027-01-20",
                "fromAirport": {"airport": "SEA"},
                "toAirport": {"airport": "LAX"},
                "maxStops": 1,
                "airlines": ["AS", "UA"],
                "earliestDepartureHour": 9,
                "latestDepartureHour": 20,  # Google keeps every flight before 21:00
                "latestArrivalHour": 22,
            }
        ],
        "seat": "BUSINESS",
        "passengers": ["ADULT"],
        "maxPrice": 251,
        "trip": "ONE_WAY",
    }


def test_nonstop_leaves_out_a_flight_that_stops_under_one_number(mcp_server):
    """Skiplagged lists UA 820 LAX-HKG-BKK a second time, as Air India's nonstop AI 820."""
    leg = search.Leg("Outbound", ["LAX"], ["BKK"], [DAY], Filters(max_stops=0), ["sky"])
    with mcp_server(skiplagged, {"structuredContent": SKIPLAGGED_ANSWER}):
        rows, errors, _ = search.run(leg, workers=1)
    assert ([r["flights"] for r in rows if not r["stops"]], errors) == (["AI 820"], [])
    assert search.ranked(rows, leg.filters) == []


def test_a_flight_that_cannot_be_read_costs_only_itself(mcp_server):
    def flight(price=99, airport="LAX", time="2027-01-20T08:00:00"):
        end = {"airport": airport, "dateTime": time} if airport else {"dateTime": time}
        return {"price": {"usdAmount": price}, "departure": {"airport": "SEA", "dateTime": time}, "arrival": end}

    bad = [flight(airport=None), flight(price="sold out"), flight(time="soon"), flight(time="2027-01-20")]
    flights = [*bad, flight(time="2027-01-20 08:00:00")]
    leg = search.Leg("Outbound", ["SEA"], ["LAX"], [DAY], Filters(arrive_by="12:00"), ["sky"])
    with mcp_server(skiplagged, {"structuredContent": {"flights": flights}}):
        rows, errors, _ = search.run(leg, workers=1)
    assert [(r["price"], r["dep"]) for r in search.ranked(rows, leg.filters)] == [(99, "2027-01-20T08:00:00")]
    assert errors == ["sky SEA-LAX 2027-01-20: could not read 4 of 5 flights (KeyError: 'airport')"]


@pytest.mark.parametrize(
    "source, answer, error",
    [
        (kiwi, {"itineraries": [], "error": "These dates are in the past"}, "dates are in the past"),
        (kiwi, {"itineraries": [], "error": None}, None),
        (kiwi, {"itineraries": [{"price": 95, "outbound": {"segments": []}}]}, "could not read 1 of 1 flights"),
        (kiwi, {"itineraries": [{"price": 95}]}, "could not read 1 of 1 flights"),
        (skiplagged, {"message": "try later"}, "no flights in the answer"),
    ],
)
def test_an_mcp_failure_is_an_error_but_no_flights_is_not(mcp_server, clock, source, answer, error):
    expected = pytest.raises(RuntimeError, match=error) if error else nullcontext()
    with mcp_server(source, {"structuredContent": answer}), expected:
        assert source.search("SEA", "LAX", DAY, Filters()) == []
    assert clock.waits == []


@pytest.mark.parametrize(
    "source, busy, answer, wait",
    [
        (kiwi, {"structuredContent": {"itineraries": [], "error": "Something went wrong."}}, {"itineraries": []}, 5),
        (
            skiplagged,
            {"isError": True, "content": [{"text": "Flight search is busy right now. Try again in 1 seconds."}]},
            {"flights": []},
            1,
        ),
    ],
)
def test_a_busy_mcp_server_is_asked_again(mcp_server, clock, source, busy, answer, wait):
    with mcp_server(source, busy, {"structuredContent": answer}) as sent:
        assert source.search("SEA", "LAX", DAY, Filters()) == []
    assert (len(sent), clock.waits) == (2, [wait])


def award_page(miles=7500, lands="2027-01-20T11:00:00", flight="AS1"):
    """The detail page of one award from SEA to LAX."""
    segment = {
        "departure_info": {"airport": {"airport_code": "SEA"}, "date_time": "2027-01-20T08:00:00"},
        "arrival_info": {"airport": {"airport_code": "LAX"}, "date_time": lands},
        "flight": {"number": flight},
        "cabin": "Economy",
    }
    return {"routes": [{"segments": [segment], "payment": {"miles": miles}}]}


@pytest.fixture
def award_search(serve, monkeypatch, clock):
    """pointsyeah.search against a local server that gives `pages` in turn. A page is a search answer, an HTTP
    status, or a list with a detail page (or a summary row) for each award. A detail page takes `delay` seconds."""
    monkeypatch.setattr(pointsyeah, "time", clock)

    def run(*pages, total=None, delay=0):
        left, details = list(pages), []

        def summary(item, host):
            if isinstance(item, dict) and "program" in item:
                return item
            details.append(item)
            return {"program": "AS", "detail_url": f"http://{host}/2027-01-01/{len(details) - 1}"}

        def reply(path, body, headers):
            if path == "/":
                answer = left.pop(0)
                if isinstance(answer, list):
                    rows = [summary(item, headers["Host"]) for item in answer]
                    answer = {"total": len(rows) if total is None else total, "results": rows}
            else:
                clock.now += delay
                answer = details[int(path.split("/")[-1])]
            return (answer, {}) if isinstance(answer, int) else (200, answer)

        with serve(reply) as url:
            monkeypatch.setattr(pointsyeah, "URL", url + "/")
            return pointsyeah.search(["SEA"], ["LAX"], DAY, DAY)

    return run


def test_the_award_route_shows_a_change_of_airport(award_search):
    page = award_page()
    [first] = page["routes"][0]["segments"]
    stop = {"airport": {"airport_code": "SFO"}, "date_time": "2027-01-20T09:00:00"}
    leaves = {"airport": {"airport_code": "OAK"}, "date_time": "2027-01-20T10:00:00"}
    page["routes"][0]["segments"] = [{**first, "arrival_info": stop}, {**first, "departure_info": leaves}]
    [[row], warnings] = award_search([page])
    assert (row["route"], row["stops"], warnings) == ("SEA-SFO/OAK-LAX", 1, [])


@pytest.mark.parametrize("status, waits", [(403, []), (429, [15, 30, 60])])
def test_pointsyeah_waits_out_a_rate_limit_but_not_a_refused_key(award_search, clock, status, waits):
    with pytest.raises(Blocked, match=f"HTTP {status}"):
        award_search(*[status] * 4)
    assert clock.waits == waits


@pytest.mark.parametrize(
    "bad, warning",
    [
        ({"program": "AS"}, "1 of 2 award detail pages failed"),
        ({"program": "AS", "detail_url": None}, "1 of 2 award detail pages failed"),
        ({"routes": None}, "1 of 2 award detail pages failed"),
        ({"message": "not found"}, "1 of 2 award detail pages failed"),
        (404, "1 of 2 award detail pages failed"),
        (award_page(flight=None), "could not read 1 of 2 flights"),
        (award_page(lands="2027-01-20"), "could not read 1 of 2 flights"),
        (award_page(miles="7,500"), "could not read 1 of 2 flights"),
    ],
)
def test_pointsyeah_award_that_cannot_be_read_costs_only_itself(award_search, bad, warning):
    rows, warnings = award_search([bad, award_page()])
    assert [(r["miles"], r["flights"], r["arr"]) for r in rows] == [(7500, "AS1", "2027-01-20T11:00:00")]
    assert [w.split(" (")[0] for w in warnings] == [warning]


@pytest.mark.parametrize(
    "page, reason",
    [
        ({"success": False, "error": "quota exceeded"}, ": quota exceeded"),
        ([], "; use fewer dates or airports"),
    ],
)
def test_pointsyeah_keeps_the_pages_before_the_last_one(award_search, page, reason):
    rows, [warning] = award_search([award_page()], page, total=120)
    assert len(rows) == 1
    assert warning.startswith(f"read 1 of 120 award rows{reason}")


def test_pointsyeah_failed_search_is_an_error_but_no_awards_is_not(award_search, clock):
    assert award_search({"total": 0, "results": None}) == ([], [])
    with pytest.raises(RuntimeError, match="quota exceeded"):
        award_search({"success": False, "error": "quota exceeded"})
    assert clock.waits == []
    assert len(award_search({"message": "Internal server error"}, [award_page()])[0]) == 1
    assert clock.waits == [2]


def test_pointsyeah_stops_reading_detail_pages_when_the_time_is_up(award_search):
    rows, warnings = award_search([award_page()] * 40, delay=300)
    assert 1 <= len(rows) <= 16  # the pages that were in flight
    assert warnings == [f"{40 - len(rows)} of 40 award detail pages failed"]


OFFERS = json.loads((FIXTURES / "letsfg.json").read_text())


@pytest.fixture
def letsfg_search(serve, monkeypatch, clock):
    """letsfg.search against a local server that gives `replies` in turn and then repeats the last.
    A number is an HTTP status without an answer. Returns (rows, search request)."""
    monkeypatch.setattr(letsfg.oauth, "access_token", lambda provider: "secret")
    monkeypatch.setattr(letsfg, "time", clock)
    monkeypatch.setattr(letsfg, "POLL_S", 30)

    def run(*replies, **limits):
        left, sent = list(replies), {}

        def reply(path, body, headers):
            if headers["Authorization"] != "Bearer secret":
                return 401, {}
            if path == "/api/search":
                sent.update(json.loads(body))
                return 200, {"search_id": "ws_1", "status": "searching"}
            assert path == "/api/results/ws_1"
            answer = left.pop(0) if left[1:] else left[0]
            return (answer, {"retry_after": 60}) if isinstance(answer, int) else (200, answer)

        with serve(reply) as url:
            monkeypatch.setattr(letsfg, "URL", url)
            return letsfg.search("LAX", "LHR", DAY, Filters(**limits)), sent

    return run


def test_letsfg_offers(letsfg_search):
    (nonstop, split, partner), sent = letsfg_search({"status": "completed", "offers": OFFERS})
    assert (nonstop["price"], nonstop["stops"], nonstop["flights"], nonstop["note"]) == (255, 0, "AS237", "")
    assert (split["route"], split["stops"], split["note"]) == ("LAX-YVR-YYC-LHR", 2, "split ticket")
    assert (split["airline"], split["flights"]) == ("Air Canada, WestJet", "AC551+AC212+WS2")
    assert (split["dep"], split["arr"]) == ("2027-02-10T07:20:00", "2027-02-11T12:50:00")
    assert split["link"].endswith("/en?stage=results&sid=ws_1&offer=wo_69950cd96c20&cur=USD")
    assert (partner["flights"], partner["note"]) == ("UA8861+LH2476", "")
    assert (sent["date_from"], sent["origin_all_airports"], "cabin" in sent) == ("2027-01-20", True, False)


def test_letsfg_waits_for_late_split_tickets(letsfg_search):
    rows, _ = letsfg_search(
        {"status": "searching", "offers": []},
        {"status": "completed", "split_ticket_pending": True, "offers": OFFERS[:1]},
        {"status": "completed", "split_ticket_pending": False, "offers": OFFERS},
    )
    assert len(rows) == 3


NONSTOP, SPLIT, PARTNER = OFFERS


def without(item, *keys):
    return {k: v for k, v in item.items() if k not in keys}


@pytest.mark.parametrize(
    "offer, flights, route, stops",
    [
        (without(NONSTOP, "segments"), "", "SEA-LAX", 0),
        ({**without(NONSTOP, "segments"), "flight_number": "AS237"}, "AS237", "SEA-LAX", 0),
        (
            {**NONSTOP, "flight_number": "AS237", "segments": [without(NONSTOP["segments"][0], "flight_number")]},
            "AS237",
            "SEA-LAX",
            0,
        ),
        (
            {**PARTNER, "segments": [PARTNER["segments"][0], {**PARTNER["segments"][1], "origin": "FMM"}]},
            "+".join(s["flight_number"] for s in PARTNER["segments"]),
            "LAX-MUC/FMM-LHR",
            1,
        ),
        # One number of two would look like a nonstop.
        (
            {**PARTNER, "segments": [PARTNER["segments"][0], without(PARTNER["segments"][1], "flight_number")]},
            "",
            "LAX-MUC-LHR",
            1,
        ),
        ({**PARTNER, "stops": 0}, "UA8861+LH2476", "LAX-MUC-LHR", 1),
        ({**NONSTOP, "stops": 1}, "AS237", "SEA-LAX", 1),
    ],
)
def test_letsfg_reads_an_offer_with_missing_or_conflicting_fields(letsfg_search, offer, flights, route, stops):
    [r], _ = letsfg_search({"status": "completed", "offers": [offer]})
    assert (r["flights"], r["route"], r["stops"]) == (flights, route, stops)


@pytest.mark.parametrize(
    "marks, note",
    [
        ({"is_combo": True}, "split ticket"),
        ({"split_ticket": True}, "split ticket"),
        ({"conditions": {"split_ticket": "true", "self_transfer": "unprotected"}}, "split ticket"),
        ({"trip_breakdown": SPLIT["trip_breakdown"]}, "split ticket"),  # one entry for each ticket
        ({"conditions": {"self_transfer": "unprotected"}}, "self-transfer"),
        ({"self_transfer": "protected"}, "self-transfer"),
        ({"split_ticket": False, "conditions": {"fare_family": "Basic"}}, ""),
    ],
)
def test_letsfg_notes_separate_tickets(letsfg_search, marks, note):
    [r], _ = letsfg_search({"status": "completed", "offers": [{**PARTNER, **marks}]})
    assert r["note"] == note


def test_letsfg_survives_a_failed_poll(letsfg_search):
    rows, _ = letsfg_search(502, 502, {"status": "completed", "offers": OFFERS})  # the first poll tries twice
    assert len(rows) == 3


def test_letsfg_says_when_the_time_is_up(letsfg_search):
    with pytest.raises(RuntimeError, match="no answer within 4 minutes"):
        letsfg_search({"status": "searching", "offers": []})


@pytest.mark.parametrize(
    "replies, error",
    [
        ([{"status": "searching", "offers": OFFERS}], "no full answer within 4 minutes"),
        ([{"status": "searching", "offers": OFFERS}, {"status": "failed", "offers": []}], "status 'failed'"),
        ([{"status": "searching", "offers": OFFERS}, 404], "HTTP 404"),
        ([{"status": "failed", "offers": [*OFFERS, {}]}], "could not read 1 of 4 flights .*; search stopped"),
    ],
)
def test_letsfg_keeps_the_offers_of_a_search_that_does_not_finish(letsfg_search, replies, error):
    with pytest.raises(Unreadable, match=error) as failure:
        letsfg_search(*replies)
    assert [r["price"] for r in failure.value.rows] == [255, 354, 801]


def test_letsfg_reports_refused_polls_and_waits_as_long_as_the_site_asks(letsfg_search, clock):
    with pytest.raises(Blocked, match="HTTP 429"):
        letsfg_search(429)
    first, *later = clock.waits
    assert (first, min(later)) == (letsfg.POLL_S, 60)
    assert sum(clock.waits) <= letsfg.MAX_WAIT_S


def test_letsfg_failure_is_an_error_but_no_flights_is_not(letsfg_search):
    rows, sent = letsfg_search({"status": "completed", "offers": []}, cabin="business")
    assert (rows, sent["cabin"]) == ([], "C")
    with pytest.raises(RuntimeError, match="'failed'"):
        letsfg_search({"status": "failed", "offers": []})


def test_letsfg_asks_for_a_new_login_when_the_token_is_refused(letsfg_search, monkeypatch):
    monkeypatch.setattr(letsfg.oauth, "access_token", lambda provider: "revoked")
    with pytest.raises(RuntimeError, match="flights --login lfg"):
        letsfg_search()


@pytest.mark.parametrize(
    "airlines, flights",
    [
        (("UA",), ["UA8861+LH2476"]),  # one ticket from United, with a partner flight
        (("AC",), []),  # the second ticket is on WestJet
        (("AC", "WS"), ["AC551+AC212+WS2"]),
    ],
)
def test_letsfg_keeps_only_the_asked_airlines(letsfg_search, airlines, flights):
    rows, _ = letsfg_search({"status": "completed", "offers": OFFERS}, airlines=airlines)
    assert [r["flights"] for r in rows] == flights


def frontier_page(**fares):
    leg = {
        "departureStation": "SEA",
        "arrivalStation": "LAS",
        "departureDate": "2027-01-20T06:00:00",
        "arrivalDate": "2027-01-20T08:35:00",
        "flightNumber": 1,
    }
    return flight_data(journeys=[{"flights": [{"legs": [leg], **fares}]}])


def flight_data(**data):
    return f"<script>FlightData = '{html.escape(json.dumps(data))}';\n</script>"


@pytest.fixture
def frontier_search(monkeypatch):
    """frontier.search, or its search_miles, when the site gives one answer. `links` holds the pages it asked for."""

    def run(status, page, search=frontier.search):
        answer = SimpleNamespace(status_code=status, text=page)
        monkeypatch.setattr(
            "primp.Client", lambda **_: SimpleNamespace(get=lambda url: run.links.append(url) or answer)
        )
        return search("SEA", "LAS", DAY, Filters())

    run.links = []
    return run


def test_frontier_failure_is_an_error_but_no_service_is_not(frontier_search, clock):
    assert frontier_search(200, flight_data(journeys=None)) == []  # a route that Frontier does not fly
    assert frontier_search(200, flight_data(journeys=[{"flights": None}])) == []  # no flight on that day
    with pytest.raises(RuntimeError, match="could not read 1 of 1 flights"):
        frontier_search(200, frontier_page(standardFare="59.0", standardFareKey="k"))
    with pytest.raises(Blocked, match="HTTP 403"):
        frontier_search(403, "")
    assert clock.waits == []
    with pytest.raises(RuntimeError, match="HTTP 503"):
        frontier_search(503, "")
    assert clock.waits == [1, 2, 4]


@pytest.mark.parametrize(
    "page, error",
    [
        ("x" * 200001, "no FlightData"),
        ("<script>FlightData = '{}'</script>", "new format"),
        (flight_data(trips=[]), "new format"),
        (flight_data(journeys=[{"flights": [{"legs": []}]}]), "could not read 1 of 1 flights"),
    ],
)
def test_frontier_page_that_changed_is_an_error(frontier_search, page, error):
    with pytest.raises(RuntimeError, match=error):
        frontier_search(200, page)


def test_frontier_reports_a_crash_in_primp(monkeypatch):
    class Panic(BaseException):
        """Not an Exception, like the one that primp's Rust code raises."""

    def client(**_):
        raise Panic("in Rust code")

    def run():
        with pytest.raises(RuntimeError) as failure:
            frontier.search("SEA", "LAS", DAY, Filters())
        answers.put(str(failure.value))

    monkeypatch.setattr("primp.Client", client)
    answers = queue.Queue()
    threading.Thread(target=run, daemon=True).start()  # a search that hangs fails the test
    assert answers.get(timeout=5) == "Panic: in Rust code"


def frontier_miles_page(**change):
    """The page of two real flights with prices in miles, with `change` made to the first one."""
    page = json.loads((FIXTURES / "frontier_miles.json").read_text())
    page["journeys"][0]["flights"][0] |= change
    return flight_data(**page)


def test_frontier_miles_reads_an_award(frontier_search):
    [nonstop, last_seat] = frontier_search(200, frontier_miles_page(), frontier.search_miles)
    [link] = frontier_search.links
    assert link.endswith("&ADT=1&loy=true")
    assert nonstop == {
        "prog": "F9",
        "miles": 20000,
        "tax": 5.6,
        "seats": 0,
        "flights": "F9 2015",
        "from_": "DEN",
        "to": "LAS",
        "route": "DEN-LAS",
        "dep": "2026-12-29T07:07:00",
        "arr": "2026-12-29T08:12:00",
        "stops": 0,
        "date": "2026-12-29",
        "cabin": "Economy",
        "seen": "2026-12-24",
    }
    assert (last_seat["seats"], last_seat["stops"], last_seat["cabin"]) == (1, 1, "Economy/Economy")


def test_frontier_miles_leaves_out_a_flight_without_award_seats(frontier_search):
    page = frontier_miles_page(standardFare=-1.0, milesFare=-1.0)
    assert [r["stops"] for r in frontier_search(200, page, frontier.search_miles)] == [1]


def test_frontier_miles_never_reads_dollars_as_miles(frontier_search):
    page = frontier_miles_page(isMonetary=True, standardFare=53.98)
    with pytest.raises(Unreadable, match=r"could not read 1 of 2 flights .*in dollars") as failure:
        frontier_search(200, page, frontier.search_miles)
    assert [r["stops"] for r in failure.value.rows] == [1]


@pytest.mark.parametrize(
    "standard, den, gowild, price, note",
    [
        (59.0, 57.0, 16.0, 59.0, "Discount Den $57, GoWild $16 (1 seat left)"),
        (59.0, 59.0, -1.0, 59.0, ""),  # Discount Den saves nothing here
        (-1.0, -1.0, -1.0, None, ""),  # listed but not for sale
    ],
)
def test_frontier_fares(frontier_search, standard, den, gowild, price, note):
    fares = {"standardFare": standard, "discountDenFare": den, "goWildFare": gowild}
    keys = {name + "Key": "k" if amount > 0 else "" for name, amount in fares.items()}
    [r] = frontier_search(200, frontier_page(**fares, **keys, goWildFareSeatsRemaining="1 Seat Left!"))
    assert (r["route"], r["flights"], r["price"], r["note"]) == ("SEA-LAS", "F9 1", price, note)
    [link] = frontier_search.links
    assert link.endswith("&ADT=1&mon=true")


ALASKA_ANSWER = (FIXTURES / "alaska.jsonl").read_text()


@pytest.fixture
def alaska_search(serve, monkeypatch):
    """alaska.search, or another search of that source, when the site gives `answers` in turn: texts, or (status, text).
    `paths` holds the pages it asked for."""

    def run(*answers, search=alaska.search, **limits):
        left = [a if isinstance(a, tuple) else (200, a) for a in answers]
        with serve(lambda path, *_: run.paths.append(path) or left.pop(0)) as url:
            monkeypatch.setattr(alaska, "URL", url)
            return search("SEA", "LHR", DAY, Filters(**limits))

    run.paths = []
    return run


def test_alaska_reads_a_flight(alaska_search):
    nonstop, *_ = alaska_search(ALASKA_ANSWER)
    assert nonstop.pop("link").endswith("?A=1&C=0&L=0&O=SEA&D=LHR&OD=2027-01-20&RT=false")
    assert nonstop == {
        "price": 671.5,
        "airline": "Alaska Airlines",
        "from_": "SEA",
        "to": "LHR",
        "dep": "2027-01-20T18:40:00",
        "arr": "2027-01-21T12:20:00",
        "stops": 0,
        "route": "SEA-LHR",
        "flights": "AS 100",
        "codeshares": "",
        "note": "Saver (Main $792)",
        "hidden_city": False,
    }
    without_main = ALASKA_ANSWER.replace('"MAIN"', '"GONE"')
    assert alaska_search(without_main)[0]["note"] == "Saver"


def test_alaska_shows_the_stops_under_one_flight_number(alaska_search):
    r = alaska_search(ALASKA_ANSWER)[-1]
    assert (r["flights"], r["route"], r["stops"]) == ("AS 65", "KTN-WRG-PSG-JNU-ANC", 3)


@pytest.mark.parametrize(
    "limits, expected",
    [
        ({"airlines": ("AS",)}, [("AS 100", 671.5, "Saver (Main $792)"), ("AS 65", 290.4, "")]),
        (
            {"cabin": "business"},
            [("AS 100", 3983.5, ""), ("AS 26+BA 182", 12087, "first/business"), ("AS 65", 540.4, "")],
        ),
        ({"cabin": "first"}, [("AS 26+BA 182", 14812, ""), ("AS 65", 540.4, "")]),
    ],
)
def test_alaska_applies_the_airlines_and_the_cabin_of_the_longest_flight(alaska_search, limits, expected):
    assert [(r["flights"], r["price"], r["note"]) for r in alaska_search(ALASKA_ANSWER, **limits)] == expected


def test_alaska_failure_is_an_error_but_no_service_is_not(alaska_search, clock):
    page = '{"type":"data","nodes":[]}\n'
    assert alaska_search(page + '{"type":"chunk","id":1,"data":[{"rows":1},[]]}\n') == []
    with pytest.raises(RuntimeError, match="does not know an airport"):
        alaska_search('{"type":"redirect","location":"/search/?errorRedirect=true"}')
    with pytest.raises(Blocked, match="HTTP 406"):  # the page for a client that the site takes for a bot
        alaska_search((406, "<!doctype html>"))
    assert clock.waits == []
    with pytest.raises(RuntimeError, match="no list of flights"):
        alaska_search(*[page + '{"type":"chunk","id":1,"error":1}\n'] * 4)
    assert clock.waits == [1, 2, 4]


def test_alaska_points_reads_an_award(alaska_search):
    _, award = alaska_search((FIXTURES / "alaska_points.jsonl").read_text(), search=alaska.SOURCE.miles)
    [path] = alaska_search.paths
    assert path.endswith("&OD=2027-01-20&RT=false&ShoppingMethod=onlineaward")
    assert award == {
        "prog": "AS",
        "miles": 35000,
        "tax": 25.6,
        "seats": 9,
        "flights": "AA 2069+AA 86",
        "from_": "SEA",
        "to": "LHR",
        "route": "SEA-ORD-LHR",
        "dep": "2027-01-20T06:00:00",
        "arr": "2027-01-21T08:35:00",
        "stops": 1,
        "date": "2027-01-20",
        "cabin": "Economy/Economy",
        "seen": "2026-12-24",
    }


@pytest.mark.parametrize(
    "cabin, expected",
    [
        ("premium", [("AA 2069+AA 86", 45000, "Economy/Premium Economy")]),
        ("business", [("AS 100", 225000, "Business"), ("AA 2069+AA 86", 70000, "First/Business")]),
    ],
)
def test_alaska_points_names_the_cabin_of_each_flight(alaska_search, cabin, expected):
    page = (FIXTURES / "alaska_points.jsonl").read_text()
    awards = alaska_search(page, search=alaska.SOURCE.miles, cabin=cabin)
    assert [(r["flights"], r["miles"], r["cabin"]) for r in awards] == expected


def test_alaska_points_shows_the_cheapest_fare_in_the_cabin(alaska_search):
    page = (FIXTURES / "alaska_points.jsonl").read_text().replace('"BUSINESS"', '"COACH"')  # two fares in one cabin
    assert [r["miles"] for r in alaska_search(page, search=alaska.SOURCE.miles)] == [30000, 35000]


def test_alaska_points_never_reads_dollars_as_points(alaska_search):
    # atmosPoints is -1 in this answer, and its table ends with a number that must not count as the points.
    with pytest.raises(Unreadable, match="could not read 3 of 3 flights"):
        alaska_search(ALASKA_ANSWER, search=alaska.SOURCE.miles)
