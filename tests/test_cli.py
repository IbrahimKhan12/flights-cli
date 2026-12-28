import datetime as dt
import io
import json
import os
import re
import select
import signal
import struct
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch

import pytest
from rich.console import Console
from rich.live import Live
from rows import award_row, fare_row

from flights_cli import query
from flights_cli.cli import live, tables
from flights_cli.cli import main as cli
from flights_cli.sources import SOURCES
from flights_cli.sources.base import AWARD, DEEP, FARE, Source

TRIP = ["SEA", "LAX", "2027-01-20"]
fail = Mock(side_effect=RuntimeError("site is down"))


def terminal(width, file=None):
    """A person's terminal, without the color codes that FORCE_COLOR would add."""
    return Console(file=file or io.StringIO(), width=width, height=50, force_terminal=False, highlight=False)


@pytest.fixture
def use(monkeypatch):
    def install(*sources):
        SOURCES.clear()
        SOURCES.update({s.name: s for s in sources})
        monkeypatch.setenv("FLIGHTS_SOURCES", ",".join(SOURCES))
        monkeypatch.setattr("flights_cli.search._SEM", {name: threading.Semaphore() for name in SOURCES})

    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)}
    signal.signal(signal.SIGINT, signal.default_int_handler)  # a background job starts with SIGINT ignored
    before = threading.enumerate()
    with patch.dict(SOURCES):
        yield install
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
        for thread in set(threading.enumerate()) - set(before):  # a late call would run a source of the next test
            thread.join(10)
            assert not thread.is_alive()


@pytest.fixture
def stuck(use, monkeypatch):
    """A search that answers only when the test ends. A run that stops before that raises SystemExit."""
    monkeypatch.setattr(cli.os, "_exit", sys.exit)
    ended = threading.Event()
    yield lambda *_: ended.wait(30) and []
    ended.set()


def test_a_run_merges_every_kind_of_source(use, tmp_path, capsys):
    use(
        Source("quick", "", lambda *a: [fare_row(150)], FARE),
        Source("slow", "", lambda *a: [fare_row(100), fare_row(50, to="SNA")], DEEP),  # SNA was not asked for
        Source("miles", "", lambda *a: ([award_row("AA", 10000, tax=0)], ["read 1 of 2 award rows"]), AWARD),
    )
    out = tmp_path / "out.json"
    assert cli.main([*TRIP, "--points", "--json", str(out)]) == 0
    saved = json.loads(out.read_text())
    [row] = saved["legs"]["Outbound SEA -> LAX"]
    [award] = saved["points"]["Outbound SEA -> LAX"]
    assert (row["price"], row["prices"], award["cpp"]) == (100, "slow:$100 quick:$150", 1.0)
    assert saved["errors"] == ["miles SEA-LAX: read 1 of 2 award rows"]
    assert "FINAL" in capsys.readouterr().out


@pytest.mark.parametrize("trip", [TRIP, ["LAX", "SOCAL", "2027-01-20"]])  # LAX to its own metro area makes no call
def test_a_deep_source_alone_prints_one_table(use, capsys, trip):
    use(Source("slow", "", lambda *a: [fare_row(100)], DEEP))
    cli.main(trip)
    assert capsys.readouterr().out.count("Outbound") == 1


def test_an_award_keeps_the_normal_cash_price_of_its_flight(use, tmp_path):
    use(
        Source("sky", "", lambda *a: [fare_row(300), fare_row(60, hidden_city=True)]),
        Source("miles", "", lambda *a: ([award_row("AA", 10000, tax=0)], []), AWARD),
    )
    out = tmp_path / "out.json"
    assert cli.main([*TRIP, "--points", "--json", str(out), "--max-price", "250", "--hidden-city"]) == 0
    [award] = json.loads(out.read_text())["points"]["Outbound SEA -> LAX"]
    assert (award["cash"], award["cpp"]) == (300, 3.0)


@pytest.mark.parametrize(
    "dests, rows, kept, left_out",
    [
        ("PAR", ["CDG", "ORY"], [], "CDG,ORY, not PAR"),
        ("PAR,CDG", ["CDG", "ORY"], ["CDG"], "ORY, not PAR"),
        ("LGB", ["LAX", "SNA"], [], None),  # LGB is an airport, so it has no flights that day
    ],
)
def test_rows_left_out_for_a_city_code_are_reported(use, tmp_path, capsys, dests, rows, kept, left_out):
    def deep(origin, dest, day, filters):
        return [fare_row(100, to=code) for code in rows] if dest == dests[:3] else []

    use(
        Source("slow", "", deep, DEEP),
        Source("miles", "", lambda *a: ([dict(award_row("AA", 9000), to=code) for code in rows], []), AWARD),
    )
    out = tmp_path / "out.json"
    cli.main(["SEA", dests, "2027-01-20", "--points", "--json", str(out)])
    saved = json.loads(out.read_text())
    assert [[r["to"] for r in table] for kind in ("legs", "points") for table in saved[kind].values()] == [kept, kept]
    hint = f"flights are for {left_out}; search those airports to see them"
    wanted = [f"ERROR slow SEA-{dests[:3]} 2027-01-20: {hint}", f"ERROR miles SEA-{dests}: {hint}"] if left_out else []
    assert capsys.readouterr().err.splitlines() == wanted


def test_exit_status_is_1_only_when_nothing_came_back(use, capsys):
    use(Source("bad", "", fail))
    assert cli.main(TRIP) == 1
    assert "ERROR bad SEA-LAX 2027-01-20: site is down" in capsys.readouterr().err
    use(Source("miles", "", lambda *a: ([award_row("AA", 10000)], ["1 of 2 detail pages failed"]), AWARD))
    assert cli.main([*TRIP, "--max-miles", "5000"]) == 0


def test_a_crash_in_one_source_keeps_the_others(use, capsys):
    class Panic(BaseException):
        """Not an Exception, like the one that primp's Rust code raises."""

    crash = Mock(side_effect=Panic("in Rust code"))
    use(Source("bad", "", crash), Source("good", "", lambda *a: [fare_row(150)]))
    assert cli.main(TRIP) == 0
    out, err = capsys.readouterr()
    assert "good:$150" in out
    assert "ERROR bad SEA-LAX 2027-01-20: crashed with Panic: in Rust code" in err


def test_a_source_that_needs_setup_is_skipped_by_default_and_refused_by_name(use, capsys):
    use(Source("good", "", lambda *a: [fare_row(150)]), Source("locked", "", fail, setup=lambda: "set KEY"))
    assert cli.main(TRIP) == 0
    assert "locked skipped: set KEY" in capsys.readouterr().err
    with pytest.raises(SystemExit) as stop:
        cli.main([*TRIP, "--src", "locked"])
    assert stop.value.code == 2
    assert "locked is not set up: set KEY" in capsys.readouterr().err


def test_a_source_that_cannot_serve_the_search_is_named(use, capsys):
    use(Source("good", "", lambda *a: [fare_row(150)]), Source("own", "", fail, carrier="F9"))
    assert cli.main([*TRIP, "--src", "good,own", "--airline", "AS"]) == 0
    assert "own skipped: sells only F9 flights" in capsys.readouterr().err


ALL = [100, 200, 300, 400]
RETURN = ["--ret", "2027-01-24"]


@pytest.mark.parametrize(
    "options, found",
    [
        ([], [ALL]),
        (["--fast"], [[100, 200, 300]]),
        (["--nonstop"], [[300, 400]]),
        (["--max-stops", "1"], [[200, 300, 400]]),
        (["--after", "9"], [[200, 300, 400]]),
        (["--before", "17:00"], [[100, 200, 400]]),
        (["--arrive-by", "13:00"], [[100, 200, 400]]),
        (["--max-price", "250.5"], [[100, 200]]),
        (["--hidden-city"], [[50, *ALL]]),
        (["--cabin", "business"], [[900]]),
        (["--airline", "dl"], [[800]]),
        ([*RETURN, "--after", "9", "--arrive-by", "13:00"], [[200, 400], [100, 200, 300]]),
        ([*RETURN, "--ret-after", "9"], [ALL, [200, 300]]),
        ([*RETURN, "--ret-before", "17:00"], [ALL, [100, 200]]),
        (["--points"], [ALL, [10000, 20000]]),
        (["--points", "--max-miles", "15000"], [ALL, [10000]]),
    ],
)
def test_each_option_changes_the_result(options, found, use, tmp_path):
    def quick(origin, dest, day, filters):
        if filters.cabin == "business" or filters.airlines == ("DL",):
            return [fare_row(900 if filters.cabin == "business" else 800)]
        return [
            fare_row(50, dep="07:00", hidden_city=True),
            fare_row(100, dep="08:00", stops=2),
            fare_row(200, dep="10:00", stops=1),
            fare_row(300, dep="18:00") | {"arr": "2027-01-20T20:00:00"},
        ]

    def slow(origin, dest, day, filters):
        return [fare_row(400, dep="11:00")] if filters.cabin == "economy" and not filters.airlines else []

    miles = Source("miles", "", lambda *a: ([award_row("AA", 10000), award_row("UA", 20000)], []), AWARD)
    use(Source("quick", "", quick), Source("slow", "", slow, DEEP), miles)
    out = tmp_path / "out.json"
    points = [] if "--points" in options else ["--src", "quick,slow"]
    assert cli.main([*TRIP, *options, *points, "--json", str(out)]) == 0
    saved = json.loads(out.read_text())
    fares = [[r["price"] for r in rows] for rows in saved["legs"].values()]
    assert fares + [[r["miles"] for r in rows] for rows in saved["points"].values()] == found


@pytest.mark.parametrize(
    "setting, args, used",
    [
        ("", [], ["gf", "kiwi", "sky"]),
        ("gf,f9", [], ["gf", "f9"]),
        ("gf,f9", ["--src", "kiwi"], ["kiwi"]),
        ("gf,pts", ["--points"], ["gf", "pts"]),
    ],
)
def test_the_sources_setting_replaces_the_default(setting, args, used, monkeypatch):
    monkeypatch.setenv("FLIGHTS_SOURCES", setting)
    monkeypatch.setenv("POINTSYEAH_API_KEY", "k")
    assert cli.parse_args([*TRIP, *args]).src == used


@pytest.mark.parametrize(
    "name, value, args, message",
    [
        ("FLIGHTS_SOURCES", "gf,frontier", [], "FLIGHTS_SOURCES: unknown source frontier"),
        ("FLIGHTS_SOURCES", "lfg", [], "no source is left to search: lfg needs setup: run `flights --login lfg`"),
        ("FLIGHTS_SOURCES", "lfg", ["--fast"], "no source is left to search: --fast skips the deep search"),
        ("FLIGHTS_PROGRAMS", "[UA AA] # mine", [], "FLIGHTS_PROGRAMS: '[UA' is not a program code, like UA"),
        ("FLIGHTS_PROGRAMS", "[United American]", [], "FLIGHTS_PROGRAMS: 'UNITED' is not a program code, like UA"),
        ("FLIGHTS_PROGRAMS", "UA;AA", [], "FLIGHTS_PROGRAMS: 'UA;AA' is not a program code, like UA"),
        ("FLIGHTS_PROXIES", "http://host:1,http:/user:SECRET@host:1", [], "FLIGHTS_PROXIES: entry 2 is not like"),
        ("FLIGHTS_PROXIES", "http://host:1,http://user:1/SECRET@host:1", [], "FLIGHTS_PROXIES: entry 2 is not like"),
    ],
)
def test_a_setting_that_cannot_be_used_is_refused(name, value, args, message, monkeypatch, capsys):
    monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit):
        cli.parse_args([*TRIP, *args])
    err = capsys.readouterr().err
    assert message in err
    assert "SECRET" not in err


@pytest.mark.parametrize("args", [["--help"], TRIP, ["--login", "lfg"]])
def test_an_env_file_that_cannot_be_read_is_named(args, home, monkeypatch, capsys):
    monkeypatch.setenv("FLIGHTS_GROUPS", "")  # the environment gives this setting, so the file is read later
    (home / ".env").write_bytes(b"FLIGHTS_SOURCES=\xff")
    with pytest.raises(SystemExit) as stop:
        cli.parse_args(args)
    assert (stop.value.code, f"{home / '.env'} is not UTF-8 text" in capsys.readouterr().err) == (2, True)
    (home / ".env").unlink()
    (home / ".env").mkdir()
    with pytest.raises(SystemExit):
        cli.parse_args(args)
    reason = "Permission denied" if os.name == "nt" else "Is a directory"
    assert f"cannot read {home / '.env'}: {reason}" in capsys.readouterr().err


def test_a_login_reports_a_mistyped_proxy(monkeypatch, capsys):
    monkeypatch.setenv("FLIGHTS_PROXIES", "http:/user:SECRET@host:1")
    with pytest.raises(SystemExit) as stop:
        cli.parse_args(["--login", "lfg"])
    assert stop.value.code == 1
    assert "login failed: FLIGHTS_PROXIES: entry 1" in capsys.readouterr().err


def test_ctrl_c_during_a_login_exits_without_a_traceback(monkeypatch, capsys):
    monkeypatch.setattr(cli.oauth, "login", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(SystemExit) as stop:
        cli.parse_args(["--login", "lfg"])
    assert (stop.value.code, capsys.readouterr().err) == (130, "\nlogin stopped\n")


def test_programs_setting_applies_unless_all_programs(monkeypatch):
    monkeypatch.setenv("FLIGHTS_PROGRAMS", "UA,aa")
    monkeypatch.setenv("POINTSYEAH_API_KEY", "k")
    args = [*TRIP, "--points"]
    assert cli.parse_args(args).filters.programs == ("UA", "AA")
    assert cli.parse_args([*args, "--all-programs"]).filters.programs == ()


def test_a_programs_setting_that_hides_every_award_is_named(use, monkeypatch, capsys):
    use(Source("miles", "", lambda *a: ([award_row("UA", 9000), award_row("AA", 10000)], []), AWARD))
    monkeypatch.setenv("FLIGHTS_PROGRAMS", "[ANA]")
    assert cli.main(TRIP) == 0
    assert "FLIGHTS_PROGRAMS [ANA] hides the awards of AA, UA" in capsys.readouterr().err
    monkeypatch.setenv("FLIGHTS_PROGRAMS", "[ANA UA]")
    assert cli.main(TRIP) == 0
    assert "FLIGHTS_PROGRAMS" not in capsys.readouterr().err


@pytest.mark.parametrize(
    "args, message",
    [
        (["SEA", ",", "2027-01-20"], "no airport in ','"),
        (["SEA", "LAX", ","], "no date in ','"),
        (["SEA", "LAX", "+9999999"], "out of range"),
        ([*TRIP, "--top", "-1"], "'-1' is not a whole number"),
        ([*TRIP, "--airline", "AS,Delta"], "'DELTA' is not a 2-character airline code"),
        ([*TRIP, "--airline", ","], "no airline in ','"),
        ([*TRIP, "--json", "/missing/out.json"], "cannot write to '/missing/out.json'"),
        ([*TRIP, "--json", "/"], "cannot write to '/'"),
        ([*TRIP, "--ret", "2027-01-18,2027-01-19"], "--ret ends on 2027-01-19, before the first"),
        (["SEA", "SEA", "2027-01-20"], "SEA is both the origin and the destination"),
        ([*TRIP, "--after", "22:00", "--before", "2"], "--after 22:00 is later than --before 02:00"),
        ([*TRIP, "--after", "22:00", "--arrive-by", "6"], "--after 22:00 is later than --arrive-by 06:00"),
        ([*TRIP, "--ret", "1/24", "--ret-after", "22", "--ret-before", "2"], "--ret-after 22:00 is later than"),
        ([*TRIP, "--ret-after", "17:00"], "--ret-after and --ret-before need --ret"),
        ([*TRIP, "--ret-before", "0"], "--ret-after and --ret-before need --ret"),
        ([*TRIP, "--max-price", "0"], "'0' is not a price above 0"),
        ([*TRIP, "--max-price", "nan"], "'nan' is not a price above 0"),
        ([*TRIP, "--points", "--max-miles", "0"], "'0' is not a number of miles above 0"),
        ([*TRIP, "--max-miles", "9000"], "--max-miles and --all-programs need --points"),
        ([*TRIP, "--src", "pts", "--max-price", "100"], "--max-price needs a source of cash fares"),
        ([*TRIP, "--src", "f9", "--cabin", "business"], "no source is left to search: f9 has no business cabin"),
    ],
)
def test_bad_arguments_are_refused(args, message, monkeypatch, capsys):
    monkeypatch.setenv("POINTSYEAH_API_KEY", "k")
    with pytest.raises(SystemExit) as stop:
        cli.parse_args(args)
    assert stop.value.code == 2
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("day", ["2026-12-11", "2026-12-31", "2027-01-25"])
def test_the_examples_in_the_help_work_on_any_day(day, monkeypatch):
    monkeypatch.setattr(query, "now", lambda: dt.datetime.fromisoformat(f"{day}T12:00:00+00:00"))
    monkeypatch.setenv("POINTSYEAH_API_KEY", "k")
    examples = re.findall(r"^  flights ([^#\n]+)", cli.__doc__, re.MULTILINE)
    assert len(examples) == 7
    for example in examples:
        cli.parse_args(example.split())


def test_errors_hide_proxy_passwords(use, capsys):
    leak = Mock(side_effect=RuntimeError("cannot reach http://user:SEC(RET@host"))
    use(Source("quick", "", leak), Source("miles", "", leak, AWARD))
    assert cli.main([*TRIP, "--points"]) == 1
    err = capsys.readouterr().err
    assert (err.count("cannot reach ***@host"), "RET" in err) == (2, False)


def test_a_long_error_shows_that_it_was_cut(use, capsys):
    use(Source("bad", "", Mock(side_effect=RuntimeError("retry in 1234567890 s " * 20))))
    assert cli.main(TRIP) == 1
    [line] = capsys.readouterr().err.splitlines()
    assert line.endswith("...")


def test_the_pair_names_two_normal_fares_and_returns_after_the_outbound_lands(use, capsys):
    prices = {"SEA": {"2027-01-20": 70, "2027-01-21": 50}, "LAX": {"2027-01-20": 40, "2027-01-21": 90}}

    def search(origin, dest, day, filters):
        flights = {"SEA": "AS 505", "LAX": ""}[origin]  # Google Flights gives no flight number
        fares = (prices[origin][str(day)], 10)  # $10 is the hidden-city fare
        return [fare_row(p, dest, day=day, from_=origin, flights=flights, hidden_city=p == 10) for p in fares]

    use(Source("a", "", search))
    assert cli.main(["SEA", "LAX", "2027-01-20,2027-01-21", "--ret", "2027-01-20,2027-01-21", "--hidden-city"]) == 0
    assert (
        "Cheapest one-way pair (no hidden-city): $160 "
        "= $70 SEA-LAX 01-20 08:00 AS 505 + $90 LAX-SEA 01-21 08:00 Alaska\n"
    ) in capsys.readouterr().out


def test_a_flight_can_land_on_the_previous_date():
    dateline = {"dep": "2027-01-20T10:00:00", "arr": "2027-01-19T23:00:00"}
    assert tables.clock(dateline, False)["arr"] == "23:00 -1d"


def test_ctrl_c_in_the_live_view_reports_only_the_calls_that_failed(use, stuck, monkeypatch):
    err = io.StringIO()

    class CtrlC(Live):
        pressed = False

        def update(self, view, **_):
            assert not self.pressed, "the view still waits"
            if any("errors" in str(part) for part in view.renderables):
                self.pressed = True
                signal.raise_signal(signal.SIGINT)

    use(Source("bad", "", fail), Source("stuck", "", stuck), Source("slow", "", stuck, DEEP))
    monkeypatch.setattr(live, "Live", CtrlC)
    monkeypatch.setattr(tables, "OUT", (terminal(80), terminal(200, err)))
    monkeypatch.setattr(cli, "use_color", lambda: True)
    with pytest.raises(SystemExit) as stop:
        cli.main(["SEA", "LAX", "2027-01-20..2027-01-29"])
    assert stop.value.code == 130
    assert "ERROR bad SEA-LAX 2027-01-20: site is down" in err.getvalue()
    assert "ERROR slow" not in err.getvalue()


@pytest.mark.parametrize("kind", [FARE, DEEP, AWARD])
def test_ctrl_c_without_the_live_view_keeps_what_has_arrived(use, stuck, tmp_path, capsys, kind):
    out, answers = tmp_path / "out.json", threading.Semaphore(0)

    def ctrl_c(*_):
        for _ in range(3):
            assert answers.acquire(timeout=20)
        time.sleep(0.3)  # the run stores the three answers
        if os.name == "nt":
            signal.raise_signal(signal.SIGINT)
        else:
            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
        return stuck()

    use(
        Source("quick", "", lambda *a: answers.release() or [fare_row(150)]),
        Source("slow", "", lambda *a: answers.release() or [fare_row(100)], DEEP),
        Source("miles", "", lambda *a: answers.release() or ([award_row("AA", 10000)], []), AWARD),
        Source("stuck", "", ctrl_c, kind),
    )
    with pytest.raises(SystemExit) as stop:
        cli.main([*TRIP, "--json", str(out)])
    assert stop.value.code == 130
    saved = json.loads(out.read_text())
    [row] = saved["legs"]["Outbound SEA -> LAX"]
    [award] = saved["points"]["Outbound SEA -> LAX"]
    assert (row["prices"], award["miles"]) == ("slow:$100 quick:$150", 10000)
    assert "stopped early" in capsys.readouterr().out


def test_the_live_view_ends_when_a_leg_fails(use, monkeypatch):
    class Bounded(Live):
        updates = 0

        def update(self, *_, **__):
            self.updates += 1
            assert self.updates < 5, "the view still waits"

    use(Source("good", "", lambda *a: [fare_row(150)]))
    monkeypatch.setattr(live, "Live", Bounded)
    monkeypatch.setattr(live, "run", fail)
    monkeypatch.setattr(tables, "OUT", (terminal(80),) * 2)
    with pytest.raises(RuntimeError, match="site is down"):
        live.live_run(cli.make_legs(cli.parse_args(TRIP)), workers=1, stop=[])


LONG = {
    "airline": "Alaska, Hawaiian Airlines",
    "route": "SEA-SFO-DEN-LAX",
    "flights": "AS 1730+HA 2211+AS 5543",
    "stops": 2,
}


@pytest.mark.parametrize("width", [60, 80, 100, 120, 160, None])  # None is plain text
def test_every_value_is_whole_at_each_width(use, monkeypatch, capsys, width):
    fares = [
        Source(f"source{i}", "", lambda o, d, day, f, i=i: [fare_row(1203 + i, day=day, note="self-transfer") | LONG])
        for i in (1, 2, 3)
    ]
    award = award_row("AEROPLAN", 125000, "Business/Premium Economy", tax=205.6) | LONG
    use(*fares, Source("miles", "", lambda *a: ([award], []), AWARD))
    out = io.StringIO()
    if width:
        monkeypatch.setattr(tables, "OUT", (terminal(width, out),) * 2)
        monkeypatch.setattr(cli, "use_color", lambda: True)
    assert cli.main(["SEA", "LAX", "2027-01-20,2027-01-21", "--no-live", "--cabin", "business"]) == 0
    text = out.getvalue() if width else capsys.readouterr().out
    lines = text.splitlines()
    assert not width or max(map(len, lines)) <= width
    for first in ("$1204 ", "125,000  $205.60 "):  # the numbers of a flight stay on one line
        assert any(first in x and re.search("01-20 08:00  12:00 +2", x) for x in lines)
    words = " ".join(text.split())
    for value in (LONG["airline"], LONG["flights"], "source1:$1204 source2:$1205 source3:$1206", "self-transfer"):
        assert value in words
    for value in ("AEROPLAN", "Business/Premium Economy", "0.8", "2027-01-01"):
        assert value in words


def test_rows_show_their_date_when_several_dates_were_asked(use, capsys):
    use(
        Source("quick", "", lambda o, d, day, f: [fare_row(70, day=day)] if day.day == 21 else []),
        Source("miles", "", lambda *a: ([award_row("AA", 10000)], []), AWARD),
    )
    assert cli.main(["SEA", "LAX", "2027-01-20..2027-01-22"]) == 0
    fares, awards = capsys.readouterr().out.split("POINTS")
    assert "01-21 08:00" in fares
    assert "01-20 08:00" in awards


@pytest.mark.parametrize("color", [True, False])
def test_text_from_a_site_cannot_control_the_terminal(use, monkeypatch, capsys, color):
    text = "Air [/x]\x1b]0;OWNED\x07\x1b[2J\r\n\u202e[red]"
    use(
        Source("quick", "", lambda *a: [fare_row(150) | {"airline": text}]),
        Source("bad", "", Mock(side_effect=RuntimeError(text))),
        Source("miles", "", lambda *a: ([award_row(text, 10000)], [text]), AWARD),
    )
    out = io.StringIO()
    if color:
        monkeypatch.setattr(tables, "OUT", (terminal(200, out),) * 2)
        monkeypatch.setattr(cli, "use_color", lambda: True)
    assert cli.main(TRIP) == 0
    shown = out.getvalue() if color else "".join(capsys.readouterr())
    assert shown.count("Air [/x] ]0;OWNED  [2J   [red]") == 4  # a fare, an award and two errors
    assert all(c.isprintable() or c == "\n" for c in shown)


def test_a_terminal_without_utf8_gets_the_table(use, monkeypatch):
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(out, encoding="ascii"))
    use(Source("quick", "", lambda *a: [fare_row(150) | {"airline": "Aeroméxico"}]))
    assert cli.main(TRIP) == 0
    assert b"Aerom?xico" in out.getvalue()


def test_a_json_file_that_cannot_be_written_keeps_the_tables(use, tmp_path, capsys):
    folder = tmp_path / "gone"
    folder.mkdir()

    def search(*_):
        folder.rmdir()
        return [fare_row(150)]

    use(Source("quick", "", search))
    assert cli.main([*TRIP, "--json", str(folder / "out.json")]) == 1
    out, err = capsys.readouterr()
    assert "quick:$150" in out
    assert "ERROR cannot write" in err


def test_ctrl_c_during_the_print_loses_nothing(use, stuck, monkeypatch, tmp_path):
    saved = tmp_path / "out.json"

    class Stdout(io.TextIOWrapper):
        def write(self, text):
            if "==" in text:
                signal.raise_signal(signal.SIGINT)
            return super().write(text)

    use(Source("quick", "", lambda *a: [fare_row(150)]), Source("slow", "", stuck, DEEP))
    out = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", Stdout(out))
    try:
        with pytest.raises(SystemExit) as stop:
            cli.main([*TRIP, "--json", str(saved)])
    except KeyboardInterrupt:
        pytest.fail("a signal cut off the results")
    assert stop.value.code == 130
    assert json.loads(saved.read_text())["legs"]["Outbound SEA -> LAX"][0]["price"] == 150
    assert out.getvalue().count(b"quick:$150") == 2  # the fast table, then the final one
    assert b"stopped early" in out.getvalue()


CHILD = """
import os, sys, threading
from rows import fare_row
from flights_cli import search
from flights_cli.cli.main import main
from flights_cli.sources import SOURCES
from flights_cli.sources.base import DEEP, Source

row = fare_row(1204) | {LONG}
sources = Source("quick", "", lambda *a: [row]), Source("slow", "", lambda *a: os.read(0, 1) and [], DEEP)
SOURCES.update({s.name: s for s in sources})
search._SEM.update({s.name: threading.Semaphore() for s in sources})
sys.exit(main(["SEA", "LAX", "2027-01-20", "--src", "quick,slow", *sys.argv[1:]]))
""".replace("{LONG}", repr(LONG))


@pytest.fixture
def start(monkeypatch):
    """Start the CLI in its own process, with a slow source that waits for a byte on stdin."""
    monkeypatch.setenv("PYTHONPATH", os.pathsep.join(sys.path))
    started = []

    def popen(*args, **streams):
        started.append(subprocess.Popen([sys.executable, "-c", CHILD, *args], stdin=subprocess.PIPE, **streams))
        return started[-1]

    yield popen
    for process in started:
        process.kill()
        process.communicate()


@pytest.mark.parametrize("cut", ["closed pipe", "SIGTERM"])
def test_a_run_that_is_cut_off_ends_at_once_and_saves_its_results(start, tmp_path, cut):
    out = tmp_path / "out.json"
    process = start("--json", str(out), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert any(b"waiting for the deep search" in line for line in process.stdout)
    if cut == "SIGTERM":
        if os.name == "nt":
            pytest.skip("Windows ends a process without a signal")
        process.terminate()
    else:
        process.stdout.close()
        process.stdout = None
        if os.name == "nt":  # the run sees the closed pipe only at its next write
            process.stdin.write(b"x")
            process.stdin.flush()
    assert process.wait(20) == (0 if os.name == "nt" else 130)
    assert json.loads(out.read_text())["legs"]["Outbound SEA -> LAX"][0]["price"] == 1204
    assert process.stderr.read() == b""


def test_the_live_view_and_the_tables_follow_the_window(start, monkeypatch):
    fcntl, termios = pytest.importorskip("fcntl"), pytest.importorskip("termios")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.setenv("LINES", "50")
    monkeypatch.delenv("NO_COLOR", raising=False)
    window, tty = os.openpty()
    output = b""

    def resize(columns, lines):
        fcntl.ioctl(tty, termios.TIOCSWINSZ, struct.pack("HHHH", lines, columns, 0, 0))

    def text():
        return re.sub(r"\x1b\[(\?25)?[\d;]*[hlm]", "", output.decode(errors="ignore")).replace("\r\n", "\n")

    def read_until(find):
        nonlocal output
        end = time.monotonic() + 20
        while not (found := find()):
            assert time.monotonic() < end, text()
            if select.select([window], [], [], 1)[0]:
                output += os.read(window, 65536)
        return found

    def frame(columns, lines, shows="$1204"):
        """The first frame that fills a window of this size and shows this text."""
        for part in text().split("\x1b[H"):
            if shows in part and [len(line) for line in part.split("\n")] == [columns] * lines:
                return part
        return None

    try:
        resize(120, 24)
        process = start(stdout=tty, stderr=tty)
        assert re.search("Flights .*\n.*\n.*AS 1730.*08:00 +12:00 +2 ", read_until(lambda: frame(120, 24)))
        resize(80, 20)
        assert re.search("Departs .*\n.*\n.*[$]1204 .*08:00 +12:00 +2 ", read_until(lambda: frame(80, 20)))
        resize(7, 4)
        read_until(lambda: frame(7, 4, shows="Outboun"))
        resize(100, 24)
        process.stdin.write(b"x")
        process.stdin.flush()
        read_until(lambda: "Done in" in text())
        assert process.wait(20) == 0
    finally:
        os.close(window)
        os.close(tty)
    before, _, after = re.split(r"\x1b\[\?1049[hl]", text())
    assert before == ""  # a frame on the normal screen would leave broken lines when the window becomes narrower
    assert 80 < max(map(len, after.splitlines())) <= 100
