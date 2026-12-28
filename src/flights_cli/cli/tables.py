"""Text output: color in a person's terminal, plain text elsewhere."""

import datetime as dt
import errno
import itertools
import math
import os
import select
import sys

from rich.cells import cell_len
from rich.text import Text

from ..query import hhmm

OUT = None  # (stdout, stderr) rich Consoles after use_color() finds a person's terminal
_unread = False  # True after a write to stdout found that its reader ended

COLS = [
    ("price", "Best"),
    ("route", "Route"),
    ("airline", "Airline"),
    ("flights", "Flights"),
    ("dep", "Departs"),
    ("arr", "Arrives"),
    ("stops", "Stops"),
    ("prices", "By source"),
    ("notes", "Notes"),
]
STYLE = {"price": "bold green", "prices": "dim", "notes": "dim"}
RIGHT = ("price", "stops")
BELOW = ("notes", "prices", "flights", "airline", "route")  # these leave a narrow table, in this order
PTS_COLS = [
    ("miles", "Miles"),
    ("tax", "Tax"),
    ("cash", "Cash"),
    ("cpp", "Cents/pt"),
    ("prog", "Program"),
    ("route", "Route"),
    ("flights", "Flights"),
    ("dep", "Departs"),
    ("arr", "Arrives"),
    ("stops", "Stops"),
    ("cabin", "Cabin"),
    ("seats", "Seats"),
    ("seen", "Seen"),
]
PTS_STYLE = {"miles": "bold green", "seen": "dim"}
PTS_RIGHT = ("miles", "tax", "cash", "cpp", "stops", "seats")
PTS_BELOW = ("seen", "seats", "cabin", "flights", "cpp", "cash", "route")
LABEL = {"cash": "Cash ", "cpp": "Cents/pt ", "seats": "Seats ", "seen": "Seen "}  # for cells that left the table


def use_color():
    """Print in color from here on when stdout is a person's terminal. True when on."""
    global OUT
    if sys.stdout.isatty() and os.environ.get("TERM") != "dumb" and not os.environ.get("NO_COLOR"):
        from rich.console import Console

        for name in ("COLUMNS", "LINES"):  # rich would keep this size when the window changes
            os.environ.pop(name, None)
        OUT = (Console(highlight=False), Console(stderr=True, highlight=False))
    return OUT is not None


def clean(text):
    """Text from a site as one printable line, without terminal control codes."""
    return "".join(c if c.isprintable() else " " for c in text)


def _write(text, err=False, **how):
    global _unread
    try:
        if OUT:
            OUT[1 if err else 0].print(text, **how)
        else:
            print(text.plain, file=sys.stderr if err else sys.stdout, flush=True)
    except OSError as e:  # `| head` ended: the run still saves its results
        if e.errno != errno.EPIPE and (os.name != "nt" or e.errno != errno.EINVAL):  # Windows reports EINVAL
            raise
        _unread = _unread or not err


def say(text, style="", err=False):
    """Print one message, after the newlines that it starts with."""
    body = text.lstrip("\n")
    _write(Text("\n" * (len(text) - len(body)) + clean(body), style), err)


def reader_left():
    """True when stdout is a pipe to a command that ended, such as `| head`."""
    if os.name == "nt":  # only a write can tell
        return _unread
    poll = select.poll()
    poll.register(1, select.POLLHUP)
    return any(event & (select.POLLHUP | select.POLLERR) for _, event in poll.poll(0))


def table(rows, cols, style, right, below):
    """Text lines for the header, then for each row of dicts: [[line, ...], ...]. In a person's terminal, columns
    leave a table that is too wide, in the order of `below`. Their cells go on lines of their own under the row."""
    if not rows:
        return [[Text("(no rows)")]]
    width = OUT[0].width if OUT else math.inf
    head = dict(cols)
    cells = [{k: "" if r[k] is None else clean(str(r[k])) for k in head} for r in rows]
    size = {k: max(cell_len(c[k]) for c in (head, *cells)) for k in head}
    for k in below:
        if sum(size.values()) + 2 * (len(size) - 1) <= width:
            break
        del size[k]

    def line(cell, style):
        parts = [Text(cell[k], style.get(k, "")) for k in size]
        for k, part in zip(size, parts, strict=True):
            part.align("right" if OUT and k in right else "left", size[k])
        text = Text("  ").join(parts)
        text.rstrip()
        return text

    def under(cell):
        moved = [k for k in head if k not in size and cell[k]]
        if not moved:
            return []
        text = Text("  ").join(Text(LABEL.get(k, "") + cell[k], style.get(k, "")) for k in moved)
        indent = size[cols[0][0]] + 2
        lines = text.wrap(OUT[0], max(20, width - indent))
        for part in lines:
            part.rstrip()
            part.pad_left(indent)
        return lines

    top = [line(head, dict.fromkeys(head, "bold")), line({k: "-" * w for k, w in size.items()}, {})]
    return [top, *([line(c, style), *under(c)] for c in cells)]


def _print(blocks):
    """Print each line whole, so that the terminal wraps it again after a later change of its width."""
    for line in itertools.chain(*blocks):
        _write(line, soft_wrap=True)


def clock(r, multi):
    """Departs and arrives cells: the date when a table spans days, +1d or -1d for another arrival day."""
    days = (dt.date.fromisoformat(r["arr"][:10]) - dt.date.fromisoformat(r["dep"][:10])).days
    return {
        "dep": (r["dep"][5:10] + " " if multi else "") + hhmm(r["dep"]),
        "arr": hhmm(r["arr"]) + (f" {days:+d}d" if days else ""),
    }


def fare_table(rows, days):
    """table() of ranked fare rows from a search of `days`."""
    view = [
        dict(
            r,
            price=f"${r['price']:.0f}",
            route=r["route"] or f"{r['from_']}-{r['to']}",
            **clock(r, len(days) > 1),
        )
        for r in rows
    ]
    return table(view, COLS, STYLE, RIGHT, BELOW)


def show(title, rows, top, days):
    say(f"\n== {title}  ({len(rows)} itineraries, showing {min(len(rows), top)})", "bold")
    _print(fare_table(rows[:top], days))


def show_awards(label, rows, top, days):
    say(f"\n== POINTS {label}  ({len(rows)} award fares, showing {min(len(rows), top)})", "bold")
    view = [
        dict(
            r,
            miles=f"{r['miles']:,}",
            tax=f"${r['tax']:.2f}",
            cash=f"${r['cash']:.0f}" if r["cash"] else "",
            seats=r["seats"] if 0 < r["seats"] < 9999 else "?",
            **clock(r, len(days) > 1),
        )
        for r in rows[:top]
    ]
    _print(table(view, PTS_COLS, PTS_STYLE, PTS_RIGHT, PTS_BELOW))


def source_time(timing):
    return "   source time: " + ", ".join(f"{s} {t:.0f}s" for s, t in sorted(timing.items()))
