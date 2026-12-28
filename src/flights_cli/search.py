"""Run the sources for each leg, then filter, merge and rank what they return."""

import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from itertools import chain

from .net.proxy import redact
from .net.web import Blocked
from .query import GROUPS, Filters, matches, metros
from .sources import SOURCES
from .sources.base import AWARD, DEEP, FARE, Unreadable

_SEM = {name: threading.Semaphore(s.parallel) for name, s in SOURCES.items()}
_BLOCKS = {}  # source -> blocked calls so far (circuit breaker)


@dataclass
class Leg:
    title: str
    origins: list
    dests: list
    days: list
    filters: Filters
    sources: list  # source names
    points: bool = False  # also search the miles of every source that has them
    deep: list = field(default_factory=list)  # [(source, origin, dest, day, future)]
    awards: list = field(default_factory=list)  # [(source, future)]

    @property
    def label(self):
        return f"{self.title}  [{', '.join(x.isoformat() for x in self.days)}]"

    def of_kind(self, kind):
        return [s for s in self.sources if SOURCES[s].kind == kind and SOURCES[s].serves(self.filters)]

    @property
    def cash(self):
        return any(SOURCES[s].kind != AWARD for s in self.sources)

    def jobs(self, sources=None):
        """(source, origin, dest, day) of each call, for the fare sources unless `sources` names others."""
        return [
            (s, o, d, day)
            for day in self.days
            for o in self.origins
            for d in self.dests
            if o != d
            for s in (self.of_kind(FARE) if sources is None else sources)
        ]

    def start_background(self, pool):
        """Submit the deep searches to `pool`, and the award searches to threads of their own."""
        self.deep = [
            (s, o, d, day, pool.submit(call_source, s, o, d, day, self.filters))
            for s in self.of_kind(DEEP)
            for day in self.days
            for o in metros(self.origins)
            for d in metros(self.dests)
            if o != d
        ]
        self.awards = [
            (s, ThreadPoolExecutor(1).submit(call_source, s, self.origins, self.dests, self.days[0], self.days[-1]))
            for s in self.of_kind(AWARD)
        ]
        for s, source in SOURCES.items():
            if self.points and source.miles and source.serves(self.filters):
                own = ThreadPoolExecutor(source.parallel)
                self.awards += [(s, own.submit(_miles, *job, self.filters)) for job in self.jobs([s])]

    def _at_airports(self, rows, origins, dests):
        """(rows between the leg's airports, error) for a call that asked for origins and dests.
        Rows name real airports, so those for a city code such as PAR drop, and the error names them."""
        kept = [r for r in rows if r["from_"] in self.origins and r["to"] in self.dests]
        cities, others = [], []
        for key, codes, asked in (("from_", self.origins, origins), ("to", self.dests, dests)):
            found = {r[key] for r in rows}
            missing = [c for c in asked if c not in found and _metro(c) == c]  # a built-in group holds only airports
            if missing and (other := found.difference(codes)):
                cities += missing
                others += sorted(other)
        if not cities:
            return kept, None
        return kept, f"flights are for {','.join(others)}, not {','.join(cities)}; search those airports to see them"

    def deep_result(self, s, o, d, day, fut):
        """(rows, error) of one finished deep search; rows outside the asked airports drop."""
        rows, err = _outcome(fut.result, s, o, d, day)
        rows, left_out = self._at_airports(rows, [o], [d])
        if left_out:
            err = f"{err}; {left_out}" if err else f"{s} {o}-{d} {day}: {left_out}"
        return rows, err

    def award_results(self):
        """(rows, errors) of the finished award searches; rows outside the asked airports drop."""
        rows, errors = [], []
        for s, fut in self.awards:
            try:
                found, errs = fut.result()
            except Exception as e:  # noqa: BLE001  a failed source must not end the run
                found, errs = [], [_reason(e)]
            found, left_out = self._at_airports(found, self.origins, self.dests)
            rows += [dict(r, src=s) for r in found]
            errors += [f"{s} {','.join(self.origins)}-{','.join(self.dests)}: {e}" for e in [*errs, left_out] if e]
        return rows, errors


def call_source(s, *args, **how):
    """One source call, when its turn comes."""
    with _SEM[s]:
        return _search(s, *args, **how)


def _miles(s, o, d, day, filters):
    """The awards of source `s` for one pair and date, in the form of an AWARD search."""
    try:
        return call_source(s, o, d, day, filters, miles=True), []
    except Exception as e:  # noqa: BLE001  a failed day must not cost the others
        return e.rows if isinstance(e, Unreadable) else [], [f"{o}-{d} {day}: {_reason(e)}"]


def _search(s, *args, miles=False):
    """The search of source `s`. After 3 blocked calls the source is skipped for the rest of the run,
    so a bot wall costs seconds, not minutes."""
    if _BLOCKS.get(s, 0) >= 3:
        raise RuntimeError("skipped: source blocked earlier in this run")
    try:
        return (SOURCES[s].miles if miles else SOURCES[s].search)(*args)
    except Blocked:
        _BLOCKS[s] = _BLOCKS.get(s, 0) + 1
        raise
    except Exception:
        raise
    except BaseException as e:  # a panic in primp's Rust code, which would end the whole run
        raise RuntimeError(f"crashed with {type(e).__name__}: {e}") from e


def _reason(e):
    """Short text of an exception, without a proxy password."""
    text = redact(e)
    return text if len(text) <= 160 else text[:157] + "..."


def _outcome(call, s, o, d, day):
    """(rows, error) of one fare search; each row gets its source and date."""
    err = None
    try:
        rows = call()
    except Exception as e:  # noqa: BLE001  a failed source must not end the run
        rows, err = e.rows if isinstance(e, Unreadable) else [], f"{s} {o}-{d} {day}: {_reason(e)}"
    return [dict(r, src=s, date=day.isoformat()) for r in rows], err


def run(leg, workers, on_done=None):
    """All fare-source calls for one leg -> (rows, errors, slowest call per source).
    Each source has threads of its own, `workers` at most, so a slow one holds up only itself.
    on_done(source, rows, error) fires in the calling thread as each call finishes."""

    def one(s, o, d, day):
        with _SEM[s]:
            t = time.time()
            rows, err = _outcome(lambda: _search(s, o, d, day, leg.filters), s, o, d, day)
            return s, rows, err, time.time() - t

    rows, errs, timing = [], [], {}
    pools = {s: ThreadPoolExecutor(max(1, min(workers, SOURCES[s].parallel))) for s in leg.of_kind(FARE)}
    for f in as_completed([pools[job[0]].submit(one, *job) for job in leg.jobs()]):
        s, rs, err, sec = f.result()
        rows += rs
        timing[s] = max(timing.get(s, 0), sec)
        if err:
            errs.append(err)
        if on_done:
            on_done(s, rs, err)
    for pool in pools.values():
        pool.shutdown()
    return rows, errs, timing


def _flight_key(r):
    return r["from_"], r["to"], r["dep"][:16], r["arr"][:16]


def _numbers(*texts):
    """{'820': 'UA 820', '807': 'NH 807'} for 'UA 820+NH 807'. Partners often sell a flight under the same number,
    so the airline is not part of the key."""
    return {n.replace(" ", "")[2:]: n for n in "+".join(texts).split("+") if n}


def _same_flight(a, b):
    """Whether two rows with the same airports and times are one flight, also when partners sell it."""
    if a["stops"] and b["stops"]:
        return a["route"] == b["route"] if a["route"] and b["route"] else a["stops"] == b["stops"]
    if a["stops"] or b["stops"]:
        return True  # a real nonstop lands earlier, so one source does not name the stop
    x, y = (_numbers(r["flights"], r.get("codeshares", "")) for r in (a, b))
    return not x or not y or not x.keys().isdisjoint(y)


def _find(r, groups):
    """The group whose first row is the same flight as r, or None. A shared flight number decides between two."""
    same = [g for g in groups if _same_flight(r, g[0])]
    return max(same, key=lambda g: len(_numbers(r["flights"]).keys() & _numbers(g[0]["flights"])), default=None)


def merge(rows, hidden_city=False):
    """Same flight from several sources -> one row, with the stops of the source that shows the most.

    Unless hidden_city is set, a hidden-city fare never sets the price: it only shows in
    `prices` with a '*' and in `notes`, and a flight with no other fare drops."""
    flights = {}
    # Rows that show stops or codeshares come first, because the other rows are compared with them.
    for r in sorted(rows, key=lambda r: (-r["stops"], not r["codeshares"])):
        groups = flights.setdefault(_flight_key(r), [])
        if group := _find(r, groups):
            group.append(r)
        else:
            groups.append([r])
    out = []
    for rs in chain.from_iterable(flights.values()):
        full = max(rs, key=lambda r: (r["stops"], r["route"]))
        rs.sort(key=lambda r: (r["hidden_city"] and not hidden_city, r["price"]))
        if rs[0]["hidden_city"] and not hidden_city:
            continue
        best = dict(rs[0], stops=full["stops"], route=full["route"])
        for f in ("flights", "airline"):  # fill gaps from the richer sources
            best[f] = next((r[f] for r in rs if r[f]), "")
        if not best["stops"]:  # an award can carry any number of the flight
            numbers = _numbers(*(r[f] for r in rs for f in ("flights", "codeshares")))
            best["codeshares"] = "+".join(n for key, n in numbers.items() if key not in _numbers(best["flights"]))
        shown = {}  # the cheapest fare of each source
        for r in rs:
            shown.setdefault(r["src"] + ("*" if r["hidden_city"] else ""), r)
        best["prices"] = " ".join(
            f"{s}:${r['price']:.0f}" for s, r in sorted(shown.items(), key=lambda x: x[1]["price"])
        )
        notes = [f"{s}: {r['note']}" for s, r in shown.items() if r["note"]]
        hc = [r["price"] for r in rs if r["hidden_city"]]
        if hc and min(hc) < best["price"]:
            notes.append(f"hidden-city ${min(hc):.0f}")
        best["notes"] = ", ".join(notes)
        best["links"] = {r["src"]: r["link"] for r in reversed(rs) if r["link"]}  # a source's cheapest fare wins
        out.append(best)
    return out


def ranked(rows, f):
    """Merge fare rows into flights, keep those that pass the filters and sort them by price."""
    flights = merge([r for r in rows if r["price"] is not None], f.hidden_city)
    kept = [r for r in flights if matches(r, f) and not (f.max_price and r["price"] > f.max_price)]
    return sorted(kept, key=lambda r: (r["price"], r["dep"]))


def _metro(code):
    """The built-in group of an airport, else its own code. A user's group can hold several cities."""
    return next((name for name, codes in GROUPS.items() if code in codes), code)


def cheapest_pair(out, back):
    """(outbound, return) with the lowest total, else None. The return leaves the metro area where the
    outbound lands, after it lands, and ends in the metro area where the trip started."""
    returns = sorted(back, key=lambda r: r["dep"])
    cheapest, pairs = {}, []  # cheapest: (from, to) of the outbound -> best return that leaves late enough
    for o in sorted(out, key=lambda r: r["arr"], reverse=True):
        while returns and returns[-1]["dep"] > o["arr"]:
            b = returns.pop()
            trip = _metro(b["to"]), _metro(b["from_"])
            cheapest[trip] = min(b, cheapest.get(trip, b), key=lambda r: r["price"])
        if b := cheapest.get((_metro(o["from_"]), _metro(o["to"]))):
            pairs.append((o, b))
    return min(pairs, key=lambda pair: (pair[0]["price"] + pair[1]["price"], pair[0]["dep"]), default=None)


def award_cabin(r, cabin):
    """For each segment, whether it is in `cabin`. Programs brand economy freely (Main Basic, Blue),
    so a segment without a premium label counts as economy."""
    economy = cabin == "economy"
    labels = ("Premium", "Business", "First") if economy else cabin.capitalize()
    return tuple(economy != s.startswith(labels) for s in r["cabin"].split("/"))


def ranked_awards(rows, cash, leg):
    """Cheapest award per program, flight and cabin mix that passes the leg's filters, sorted by miles,
    with the fare of the same flight in `cash`. The live row of an airline's own site replaces a cached one."""
    f, days = leg.filters, {d.isoformat() for d in leg.days}
    enough = all if f.cabin == "economy" else any  # one premium segment is enough for a premium cabin
    fares = {}
    for r in cash:
        fares.setdefault(_flight_key(r), []).append([r])
    out = {}
    for r in sorted(rows, key=lambda r: (SOURCES[r["src"]].kind == AWARD, r["miles"], r["tax"])):
        if (
            r["date"] in days
            and (not f.programs or r["prog"] in f.programs)
            and enough(cabins := award_cabin(r, f.cabin))
            and matches(r, f)
            and (not f.airlines or any(x[:2] in f.airlines for x in r["flights"].split("+")))
        ):
            fare = _find(r, fares.get(_flight_key(r), []))
            price = fare[0]["price"] if fare else None
            cpp = round((price - r["tax"]) / r["miles"] * 100, 2) if price else None
            flights = r["flights"].replace(" ", "")
            out.setdefault((r["prog"], flights, r["dep"], cabins), dict(r, cash=price, cpp=cpp))
    kept = [r for r in out.values() if not f.max_miles or r["miles"] <= f.max_miles]
    return sorted(kept, key=lambda r: (r["miles"], r["tax"], r["dep"]))
