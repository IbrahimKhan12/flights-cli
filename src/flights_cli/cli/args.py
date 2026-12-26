"""Argument types."""

import argparse
import os
import re
from pathlib import Path

from ..config import split_list
from ..query import airports, dates
from ..sources import SOURCES


def usage_error(parse):
    """argparse type from a parser that raises ValueError or OverflowError: its message reaches the user."""

    def typed(spec):
        try:
            return parse(spec)
        except (ValueError, OverflowError) as e:
            raise argparse.ArgumentTypeError(str(e)) from None

    return typed


AIRPORTS, DATES = usage_error(airports), usage_error(dates)


def time_of_day(s):
    """'17' or '9:30' -> '17:00' / '09:30' (24-hour)."""
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?", s.strip())
    if not m or int(m.group(1)) > 23 or int(m.group(2) or 0) > 59:
        raise argparse.ArgumentTypeError(f"{s!r} is not a 24-hour HH:MM time")
    return f"{int(m.group(1)):02d}:{m.group(2) or '00'}"


def whole_number(s):
    if not s.isdecimal():
        raise argparse.ArgumentTypeError(f"{s!r} is not a whole number")
    return int(s)


def price(s):
    """'250.50' -> 250.5. A shell can turn an unquoted $200 into 00, so 0 is refused."""
    if not re.fullmatch(r"\d+(\.\d+)?", s) or not float(s):
        raise argparse.ArgumentTypeError(f"{s!r} is not a price above 0, like 250")
    return float(s)


def miles(s):
    if not s.isdecimal() or not int(s):
        raise argparse.ArgumentTypeError(f"{s!r} is not a number of miles above 0, like 25000")
    return int(s)


def _codes(spec, form, what):
    codes = tuple(split_list(spec.upper()))
    for code in codes:
        if not re.fullmatch(form, code):
            raise argparse.ArgumentTypeError(f"{code!r} is not a {what}")
    return codes


def airline_codes(spec):
    """'as,DL' -> ('AS', 'DL')."""
    if codes := _codes(spec, r"[A-Z0-9]{2}", "2-character airline code, like AS"):
        return codes
    raise argparse.ArgumentTypeError(f"no airline in {spec!r}")


def program_codes(spec):
    """'aa,UA' -> ('AA', 'UA'). PointsYeah publishes no list of its codes, so a code can be longer than an airline's."""
    return _codes(spec, r"[A-Z0-9]{2,4}", "program code, like UA")


def output_file(s):
    """A path that the run can write to when it ends."""
    path = Path(s)
    writable = os.access(path, os.W_OK) if path.exists() else os.access(path.parent, os.W_OK | os.X_OK)
    if path.is_dir() or not writable:
        raise argparse.ArgumentTypeError(f"cannot write to {s!r}")
    return path


def source_list(spec):
    """'gf,Kiwi,gf' -> ['gf', 'kiwi']."""
    names = list(dict.fromkeys(split_list(spec.lower())))
    bad = [s for s in names if s not in SOURCES]
    if bad or not names:
        raise argparse.ArgumentTypeError(
            f"unknown source {','.join(bad) or repr(spec)}; choose from {','.join(SOURCES)}"
        )
    return names
