"""One-shot flight search across many fare sources, plus award seats with --points.

  flights SEA SOCAL 12/10                       # one-way, the default sources
  flights SEA LAX +30 --ret +34                 # both directions + cheapest pair
  flights SOCAL SEA +30..+32 --nonstop --after 17:00
  flights SEA JFK 1/5 --airline DL --cabin business --src gf,kiwi
  flights SEA LAS 12/10 --json out.json         # every row with links, for follow-up
  flights SEA SOCAL 1/20 --points --nonstop     # cash fares, then award seats
  flights SEA SOCAL +30..+40 --src pts          # award seats only

Airports take codes or groups ({groups}).
Dates: M/D, M/D/YYYY, YYYY-MM-DD, today, tomorrow, +N (days from now), a,b lists, and
a..b ranges of up to 92 days. Without a year, M/D is the next such date.
Times: HH:MM or HH, 24-hour, local to the airport.

Sources for --src:
{sources}

The same flight seen by several sources is merged into one row that lists every
source's price. Prices are one adult, USD, as each source reports them. A note names its
source: "kiwi: self-transfer" means that Kiwi's fare is separate tickets with no
missed-connection protection. Verify a price in the airline's own checkout before you
rely on it.

Hidden-city fares appear only as a note ("hidden-city $94") unless --hidden-city: you
must not check a bag, cannot book a return on the same ticket, and airlines penalize
repeat use.

Award rows are cached; Seen is the snapshot date. Cents per point is
(cash - tax) / miles, with the cash fare of the same flight.

In a terminal the run shows a live view. Without it (--no-live or a pipe) the run prints
the fast sources first, then a FINAL table with the deep search merged in. Ctrl-C stops
waiting and prints what has arrived. NO_COLOR=1 gives plain text.
Exit status 1 means no row came back and at least one source call failed.
"""

import argparse
import json
import os
import signal
import sys
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import replace
from functools import partial

from .. import config
from ..net import oauth
from ..net.proxy import exits
from ..net.web import WebError
from ..query import CABINS, GROUPS, Filters
from ..search import Leg, cheapest_pair, ranked, ranked_awards, run
from ..sources import SOURCES
from ..sources.base import AWARD, DEEP
from ..sources.letsfg.source import AUTH as LETSFG
from .args import (
    AIRPORTS,
    DATES,
    airline_codes,
    miles,
    output_file,
    price,
    program_codes,
    source_list,
    time_of_day,
    whole_number,
)
from .tables import reader_left, say, show, show_awards, source_time, use_color

LOGINS = {LETSFG.name: LETSFG}
DEFAULT_SOURCES = "gf,kiwi,sky"  # when FLIGHTS_SOURCES is not set


class Login(argparse.Action):
    """--login SOURCE: log in and exit, without the search arguments."""

    def __call__(self, parser, namespace, name, option_string=None):
        try:
            oauth.login(LOGINS[name])
        except (WebError, OSError, ValueError) as e:  # ValueError: a mistyped FLIGHTS_PROXIES
            parser.exit(1, f"login failed: {e}\n")
        except KeyboardInterrupt:
            parser.exit(130, "\nlogin stopped\n")
        parser.exit(0, f"{name} is ready. Add it to --src, or to FLIGHTS_SOURCES to use it in every search.\n")


def parse_args(argv):
    head, _, rest = __doc__.partition("\n\n")
    ap = argparse.ArgumentParser(description=head, formatter_class=argparse.RawDescriptionHelpFormatter)
    try:
        config.env_file()  # every later setting can then be read
    except ValueError as e:
        ap.error(str(e))
    ap.epilog = rest.format(
        groups=", ".join({**GROUPS, **config.airport_groups()}),
        sources="\n".join(f"  {s.name:<5} {s.about}" for s in SOURCES.values()),
    )
    ap.add_argument("origins", type=AIRPORTS, help="airport codes or groups, comma-separated (SEA,PAE or SOCAL)")
    ap.add_argument("dests", type=AIRPORTS, help="same format as origins")
    ap.add_argument("dates", type=DATES, help="M/D, M/D/YYYY, YYYY-MM-DD, today, tomorrow, +N, a..b or a,b")
    ap.add_argument("--nonstop", action="store_const", const=0, dest="max_stops", help="same as --max-stops 0")
    ap.add_argument("--max-stops", type=whole_number, metavar="N", help="most stops per itinerary")
    ap.add_argument("--after", type=time_of_day, metavar="HH:MM", help="outbound leg: depart at or after")
    ap.add_argument("--before", type=time_of_day, metavar="HH:MM", help="outbound leg: depart at or before")
    ap.add_argument(
        "--arrive-by", type=time_of_day, metavar="HH:MM", help="outbound leg: arrive by, on the departure day"
    )
    ap.add_argument("--ret", type=DATES, metavar="DATES", help="return date(s): also search dests -> origins")
    ap.add_argument("--ret-after", type=time_of_day, metavar="HH:MM", help="return leg: depart at or after")
    ap.add_argument("--ret-before", type=time_of_day, metavar="HH:MM", help="return leg: depart at or before")
    ap.add_argument(
        "--src",
        type=source_list,
        metavar="LIST",
        help=f"sources, comma-separated (default: the FLIGHTS_SOURCES setting, else {DEFAULT_SOURCES})",
    )
    ap.add_argument("--fast", action="store_true", help="skip the deep search (usually under 2 min)")
    ap.add_argument("--points", action="store_true", help="also search award seats")
    ap.add_argument("--max-miles", type=miles, metavar="N", help="points: drop awards above this many miles")
    ap.add_argument("--all-programs", action="store_true", help="points: ignore the FLIGHTS_PROGRAMS setting")
    ap.add_argument(
        "--airline", type=airline_codes, metavar="CODES", default=(), help="comma IATA codes, e.g. F9 or AS,DL"
    )
    ap.add_argument("--cabin", choices=CABINS, default="economy", help="default: economy")
    ap.add_argument("--max-price", type=price, metavar="USD", help="drop fares above this price")
    ap.add_argument(
        "--hidden-city", action="store_true", help="let hidden-city fares rank (default: shown only as a note)"
    )
    ap.add_argument(
        "--top", type=whole_number, default=25, metavar="N", help="rows per table (default: 25); --json keeps every row"
    )
    ap.add_argument(
        "--workers",
        type=whole_number,
        default=8,
        metavar="N",
        help="most parallel calls to each source, per leg (default: 8; a source can have a lower limit)",
    )
    ap.add_argument("--json", type=output_file, metavar="FILE", help="write every merged row (with booking links) here")
    ap.add_argument("--no-live", action="store_true", help="print each table as its stage finishes, no live view")
    ap.add_argument("--login", action=Login, choices=LOGINS, help="log in to a source and exit")
    a = ap.parse_args(argv)
    try:
        exits()
    except ValueError as e:
        ap.error(str(e))

    def setting(name, parse, default=""):
        try:
            return parse(config.get(name) or default)
        except argparse.ArgumentTypeError as e:
            ap.error(f"{name}: {e}")

    default = setting("FLIGHTS_SOURCES", source_list, DEFAULT_SOURCES)
    if a.ret and a.ret[-1] < a.dates[0]:
        ap.error(f"--ret ends on {a.ret[-1]}, before the first outbound date {a.dates[0]} (a past M/D means next year)")
    if len({*a.origins, *a.dests}) == 1:
        ap.error(f"{a.origins[0]} is both the origin and the destination")
    if (a.ret_after or a.ret_before) and not a.ret:
        ap.error("--ret-after and --ret-before need --ret")
    for start, end in (("after", "before"), ("after", "arrive-by"), ("ret-after", "ret-before")):
        first, last = (getattr(a, name.replace("-", "_")) for name in (start, end))
        if first and last and first > last:
            ap.error(f"--{start} {first} is later than --{end} {last}, and both are times on the departure day")
    a.filters = Filters(
        cabin=a.cabin,
        airlines=a.airline,
        max_stops=a.max_stops,
        after=a.after,
        before=a.before,
        arrive_by=a.arrive_by,
        max_price=a.max_price,
        hidden_city=a.hidden_city,
        max_miles=a.max_miles,
        programs=() if a.all_programs else setting("FLIGHTS_PROGRAMS", program_codes),
    )

    asked = a.src or []
    if a.points:
        asked = asked + [s.name for s in SOURCES.values() if s.kind == AWARD and s.name not in asked]
    for name in asked:
        if todo := SOURCES[name].setup():
            ap.error(f"{name} is not set up: {todo}")
    a.skipped = {}
    if not a.src:
        a.skipped = {s: todo for s in default if (todo := SOURCES[s].setup())}
        asked = [s for s in default if s not in a.skipped and s not in asked] + asked
    a.src = asked
    if a.fast:
        a.src = [s for s in a.src if SOURCES[s].kind != DEEP]
        a.skipped = {s: todo for s, todo in a.skipped.items() if SOURCES[s].kind != DEEP}
    unfit = {
        s: f"sells only {SOURCES[s].carrier} flights" if a.cabin in SOURCES[s].cabins else f"has no {a.cabin} cabin"
        for s in a.src
        if not SOURCES[s].serves(a.filters)
    }
    a.src = [s for s in a.src if s not in unfit]
    if not a.src:
        why = [f"{s} needs setup: {todo}" for s, todo in a.skipped.items()] + [f"{s} {x}" for s, x in unfit.items()]
        ap.error(f"no source is left to search: {'; '.join(why) or '--fast skips the deep search'}")
    a.skipped |= unfit
    awards = [SOURCES[s].kind == AWARD for s in a.src]
    if (a.max_miles or a.all_programs) and not any(awards):
        ap.error("--max-miles and --all-programs need --points")
    if a.max_price and all(awards):
        ap.error("--max-price needs a source of cash fares")
    return a


def make_legs(a):
    def leg(title, o, d, days, filters):
        return Leg(f"{title} {','.join(o)} -> {','.join(d)}", o, d, days, filters, a.src)

    legs = [leg("Outbound", a.origins, a.dests, a.dates, a.filters)]
    if a.ret:
        back = replace(a.filters, after=a.ret_after, before=a.ret_before, arrive_by=None)
        legs.append(leg("Return", a.dests, a.origins, a.ret, back))
    return legs


def stop_signals():
    """A list that gets the time of every Ctrl-C and SIGTERM. The runs read it while they wait, so a signal at
    another moment cannot cut off the results. One that comes 2 s after the first ends a run that hangs."""
    got = []

    def note(*_):
        got.append(time.monotonic())
        if got[-1] - got[0] > 2:
            raise KeyboardInterrupt

    for sig in (signal.SIGINT, signal.SIGTERM):
        if signal.getsignal(sig) != signal.SIG_IGN:  # a background job keeps Ctrl-C ignored
            signal.signal(sig, note)
    return got


def wait_for(futures, stop):
    """Wait for every future. Raises KeyboardInterrupt when `stop` has a signal or nobody reads the output."""
    while wait(futures, timeout=0.2).not_done:
        if stop or reader_left():
            raise KeyboardInterrupt


def plain_run(legs, workers, top, stop):
    """Print each leg's fare table once it is ready, then wait for the deep and award searches.
    Returns ([rows, timing] per leg, errors, stopped)."""
    results, errors, stopped = [([], {}) for _ in legs], [], False

    def add(i, s, rows, err):
        results[i][0].extend(rows)
        if err:
            errors.append(err)

    pool = ThreadPoolExecutor(len(legs))
    runs = [pool.submit(run, leg, workers, partial(add, i)) for i, leg in enumerate(legs)]
    pool.shutdown(wait=False)
    try:
        for leg, fut, (rows, timing) in zip(legs, runs, results, strict=True):
            wait_for([fut], stop)
            timing.update(fut.result()[2])
            if leg.cash and (timing or not leg.deep):  # without a fast source, only FINAL has rows
                show(leg.label + ("  (fast sources)" if leg.deep else ""), ranked(rows, leg.filters), top, leg.days)
                say(source_time(timing), "dim")
        if any(leg.deep for leg in legs):
            say("\n... waiting for the deep search (every airline + travel sites, usually under 2 min)")
        wait_for([job[-1] for leg in legs for job in leg.deep + leg.awards], stop)
    except KeyboardInterrupt:
        stopped = True
    for i, leg in enumerate(legs):
        for s, *job in leg.deep:
            if job[-1].done():
                add(i, s, *leg.deep_result(s, *job))
    return [(list(rows), timing) for rows, timing in results], list(errors), stopped


def main(argv=None):
    sys.stdout.reconfigure(errors="replace")  # a terminal without UTF-8 gets ? for the characters it lacks
    a = parse_args(argv)
    t0 = time.time()
    stop = stop_signals()
    legs = make_legs(a)
    pool = ThreadPoolExecutor(6)
    for leg in legs:
        leg.start_background(pool)
    live = use_color() and not a.no_live
    for name, todo in a.skipped.items():
        say(f"{name} skipped: {todo}", "dim", err=True)
    if live:
        from .live import live_run

        results, errors, stopped = live_run(legs, a.workers, stop)
    else:
        results, errors, stopped = plain_run(legs, a.workers, a.top, stop)
    dump, awards, regular = {}, {}, []
    arrived = any(rows for rows, _ in results)
    for leg, (rows, _) in zip(legs, results, strict=True):
        rows.sort(key=lambda r: SOURCES[r["src"]].kind == DEEP)  # fast rows first: they win an equal price
        leg.awards = [(s, fut) for s, fut in leg.awards if fut.done()]  # an early stop leaves some unfinished
        if leg.awards:
            found, errs = leg.award_results()
            errors += errs
            cash = ranked(rows, replace(leg.filters, hidden_city=False, max_price=None))
            awards[leg.title] = ranked_awards(found, cash, leg)
            arrived = arrived or bool(found)
            mine, seen = leg.filters.programs, {str(r["prog"]) for r in found}
            if mine and seen and seen.isdisjoint(mine):
                say(f"FLIGHTS_PROGRAMS [{' '.join(mine)}] hides the awards of {', '.join(sorted(seen))}", err=True)
        dump[leg.title] = ranked(rows, leg.filters)
        regular.append(ranked(rows, replace(leg.filters, hidden_city=False)))
    pool.shutdown(wait=False, cancel_futures=True)
    status = 1 if errors and not arrived else 0
    if a.json:  # before the tables, so that no output problem can lose it
        try:
            with a.json.open("w") as f:
                json.dump({"legs": dump, "points": awards, "errors": errors}, f, indent=1, default=str)
        except OSError as e:
            errors.append(f"cannot write {a.json}: {e.strerror}")
            status = 1
    for leg, (rows, timing) in zip(legs, results, strict=True):
        if leg.deep or ((live or stopped) and leg.cash):
            deep = sum(SOURCES[r["src"]].kind == DEEP for r in rows)
            title = f"FINAL {leg.label}  (+{deep} deep-search offers)" if leg.deep else leg.label
            show(title, dump[leg.title], a.top, leg.days)
        if live and timing:
            say(source_time(timing), "dim")
        if leg.awards:
            show_awards(leg.label, awards[leg.title], a.top, leg.days)
    report(cheapest_pair(*regular) if a.ret else None, awards, errors, t0, stopped)
    if stopped or reader_left():
        os._exit(130 if stopped else status)  # in-flight HTTP threads would hold the exit, and a closed pipe fail it
    return status


def report(pair, awards, errors, t0, stopped):
    if pair:
        flights = " + ".join(
            f"${r['price']:.0f} {r['from_']}-{r['to']} {r['dep'][5:10]} {r['dep'][11:16]} "
            f"{r['flights'] or r['airline']}"
            for r in pair
        )
        say(f"\nCheapest one-way pair (no hidden-city): ${sum(r['price'] for r in pair):.0f} = {flights}", "bold")
        say("A same-airline round trip can price differently; check it in Google Flights.", "dim")
    skipped = [e for e in errors if "skipped: source blocked" in e]
    for e in errors:
        if e not in skipped:
            say("ERROR " + e, "red", err=True)
    if skipped:
        blocked = ", ".join(sorted({e.split()[0] for e in skipped}))
        say(f"ERROR {len(skipped)} more calls skipped: {blocked} blocked this run", "red", err=True)
    note = " (stopped early; unfinished calls dropped)" if stopped else ""
    say(
        f"\nDone in {time.time() - t0:.1f}s{note}. Prices: 1 adult USD as reported by each source; "
        "f9 = bare fare (bags extra); * = hidden-city.",
        "dim",
    )
    if awards:
        say("Points: cached rows. See the seat on the program's own site before you transfer points.", "dim")
