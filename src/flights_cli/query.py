"""What the traveler asks for: airport and date specs, and the filters a flight must pass."""

import datetime as dt
import re
from calendar import isleap
from dataclasses import dataclass

from . import config

CABINS = ("economy", "premium", "business", "first")

# Group names expand to airport lists anywhere an airport is accepted.
GROUPS = {
    "SOCAL": ["LAX", "ONT", "SNA", "LGB", "BUR"],
    "SEATTLE": ["SEA", "PAE"],
    "NYC": ["JFK", "LGA", "EWR"],
    "BAY": ["SFO", "OAK", "SJC"],
    "DC": ["IAD", "DCA", "BWI"],
    "CHI": ["ORD", "MDW"],
    "LON": ["LHR", "LGW", "LCY", "STN", "LTN", "SEN"],
}
# Groups that a deep search covers from any member. LetsFG searches SEA and PAE apart.
METROS = ("SOCAL", "NYC", "BAY", "DC", "CHI", "LON")
MAX_DAYS = 92  # any three months; each day is a call to every source


@dataclass(frozen=True)
class Filters:
    """Limits on a flight. Times are 24-hour 'HH:MM', local to the airport."""

    cabin: str = "economy"
    airlines: tuple = ()  # IATA codes; empty means every airline
    max_stops: int | None = None
    after: str | None = None  # depart at or after
    before: str | None = None  # depart at or before
    arrive_by: str | None = None  # arrive by, on the departure day
    max_price: float | None = None
    hidden_city: bool = False  # let hidden-city fares rank
    max_miles: int | None = None
    programs: tuple = ()  # award programs; empty means every program


def _members(name, groups, inside=()):
    """Airports of a group and of the groups in it, or [name]. A name inside its own group is the built-in group
    or the airport: 'BAY:[BAY SMF]' adds an airport to BAY."""
    if name in inside:
        return GROUPS.get(name, [name])
    if name not in groups:
        return [name]
    return [a for member in groups[name] for a in _members(member, groups, (*inside, name))]


def airports(spec):
    """'SEA,SOCAL' -> ['SEA','LAX','ONT','SNA','LGB','BUR'] (order kept, deduped)."""
    groups = {**GROUPS, **config.airport_groups()}
    out = []
    for tok in filter(None, re.split(r"[,\s/]+", spec.upper())):
        for code in _members(tok, groups):
            if not re.fullmatch(r"[A-Z]{3}", code):
                if code in groups:
                    raise ValueError(f"group {code} contains itself")
                raise ValueError(f"{code!r} is not a 3-letter airport code or a group ({', '.join(groups)})")
            out.append(code)
    if not out:
        raise ValueError(f"no airport in {spec!r}")
    return list(dict.fromkeys(out))


def metros(codes):
    """The first airport of each metro in codes: ['SEA', 'LAX', 'SNA'] -> ['SEA', 'LAX']."""
    first = {}
    for code in codes:
        first.setdefault(next((m for m in METROS if code in GROUPS[m]), code), code)
    return list(first.values())


def _date(tok, today):
    tok = tok.strip().lower()
    if tok in ("today", "tod"):
        return today
    if tok in ("tomorrow", "tmrw", "tom"):
        return today + dt.timedelta(days=1)
    if m := re.fullmatch(r"\+(\d+)", tok):
        return today + dt.timedelta(days=int(m.group(1)))
    try:
        if m := re.fullmatch(r"(\d{1,2})[/-](\d{1,2})[/-](\d{4})", tok):
            return dt.date(int(m.group(3)), int(m.group(1)), int(m.group(2)))
        if m := re.fullmatch(r"(\d{1,2})[/-](\d{1,2})", tok):  # 12/10 -> next such date
            year, month, day = today.year, int(m.group(1)), int(m.group(2))
            while ((month, day) == (2, 29) and not isleap(year)) or dt.date(year, month, day) < today:
                year += 1
            return dt.date(year, month, day)
        return dt.date.fromisoformat(tok)
    except ValueError:
        raise ValueError(
            f"{tok!r} is not a date. Use M/D, M/D/YYYY, YYYY-MM-DD, today, tomorrow or +N, and a..b for a range"
        ) from None


def now():
    """The time now, in the user's time zone."""
    return dt.datetime.now().astimezone()


def dates(spec):
    """'2026-12-10', '12/10', '2026-12-10..2026-12-12', '12/10,12/12', 'tomorrow' -> [date], none in the past."""
    today = now().date()
    out = []
    for part in spec.split(","):
        if ".." in part:
            a, b = (_date(x, today) for x in part.split("..", 1))
            if b < a:
                raise ValueError(f"{part.strip()!r} ends on {b}, before it starts on {a} (a past M/D means next year)")
            days = (b - a).days + 1
            if days > MAX_DAYS:
                raise ValueError(
                    f"{part.strip()!r} is {days} days, from {a} to {b}. "
                    f"A range has at most {MAX_DAYS} days (a past M/D means next year)"
                )
            out += [a + dt.timedelta(days=n) for n in range(days)]
        elif part.strip():
            out.append(_date(part, today))
    if not out:
        raise ValueError(f"no date in {spec!r}")
    # The departure airport can be in a zone where the user's yesterday has not ended. The last zone is UTC-12.
    if min(out) < (now().astimezone(dt.timezone.utc) - dt.timedelta(hours=12)).date():
        raise ValueError(f"{min(out)} is in the past")
    return sorted(set(out))


def hhmm(t):
    """'2026-12-10T21:09:00' -> '21:09'."""
    return t[11:16]


def matches(r, f):
    """Row r (stops, dep, arr) passes the stop and time limits of Filters f."""
    dep = hhmm(r["dep"])
    if f.max_stops is not None and r["stops"] > f.max_stops:
        return False
    if f.after and dep < f.after:
        return False
    if f.before and dep > f.before:
        return False
    return not f.arrive_by or (r["arr"][:10] == r["dep"][:10] and hhmm(r["arr"]) <= f.arrive_by)
