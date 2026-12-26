"""The live view: the top rows so far, redrawn as each source answers."""

import collections
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial

from rich.console import Group
from rich.live import Live
from rich.text import Text

from ..net import web
from ..search import ranked, run
from ..sources import SOURCES
from ..sources.base import DEEP
from . import tables


class Board:
    """Shared progress for the live view (updated from worker threads)."""

    def __init__(self, legs):
        self.legs, self.t0 = legs, time.time()
        self.lock = threading.Lock()
        self.rows = [[] for _ in legs]
        self.total = [collections.Counter(s for s, *_ in leg.jobs() + leg.deep + leg.awards) for leg in legs]
        self.done = [collections.Counter() for _ in legs]
        self.errs = [[] for _ in legs]
        self.paused = {}  # source -> time.monotonic() when its pause ends

    def add(self, i, s, rows, err):
        with self.lock:
            self.rows[i] += rows
            self.done[i][s] += 1
            if err:
                self.errs[i].append(err)

    def backoff(self, s, seconds):
        with self.lock:
            self.paused[s] = max(self.paused.get(s, 0), time.monotonic() + seconds)

    def finished(self):
        with self.lock:
            return self.done == self.total

    def render(self, console):
        width, height = console.size
        room = (height - 1) // len(self.legs)  # lines for each leg
        now = time.monotonic()
        parts = []
        with self.lock:
            snap, done = [list(r) for r in self.rows], [dict(d) for d in self.done]
            errs, paused = [len(e) for e in self.errs], dict(self.paused)

        for i, leg in enumerate(self.legs):
            rows = ranked(snap[i], leg.filters)
            status = Text()
            for s, tot in self.total[i].items():
                got = done[i].get(s, 0)
                status.append(f"{s} {got}/{tot}", style="green" if got >= tot else "yellow")
                if SOURCES[s].kind == DEEP:
                    status.append(f" +{sum(r['src'] == s for r in snap[i])}" if got else " (usually under 2 min)")
                if got < tot and paused.get(s, 0) > now:
                    status.append(f" (retry in {paused[s] - now:.0f}s)", style="red")
                status.append("  ")
            if errs[i]:
                status.append(f"{errs[i]} errors  ", style="red")
            status.append(f"{time.time() - self.t0:.0f}s", style="dim")
            head = Text(f"{leg.label}  ", style="bold")
            if leg.cash:
                head.append(f"{len(rows)} itineraries so far", style="dim")
            lines = [*head.wrap(console, width), *status.wrap(console, width)]
            for block in tables.fare_table(rows[:room], leg.days) if rows else []:
                if len(lines) + len(block) > room:
                    break
                lines += block
            for line in lines:
                line.no_wrap, line.overflow = True, "ellipsis"
            parts += lines
        parts.append(Text("Ctrl-C stops waiting and prints what has arrived.", style="dim"))
        return Group(*parts)


def live_run(legs, workers, stop):
    """Run every leg's fare sources at once and redraw until they and the deep and award searches finish,
    or until `stop` holds a signal. Returns ([rows, timing] per leg, errors, stopped)."""
    board = Board(legs)
    web.on_backoff = board.backoff

    def deep_done(i, s, *job):
        board.add(i, s, *legs[i].deep_result(s, *job))

    def award_done(i, s, _):
        board.add(i, s, [], None)  # main() reads the rows and errors

    for i, leg in enumerate(legs):
        for *job, fut in leg.deep:
            fut.add_done_callback(partial(deep_done, i, *job))
        for s, fut in leg.awards:
            fut.add_done_callback(partial(award_done, i, s))
    pool = ThreadPoolExecutor(len(legs))
    runs = [pool.submit(run, leg, workers, partial(board.add, i)) for i, leg in enumerate(legs)]
    pool.shutdown(wait=False)
    console = tables.OUT[0]
    stopped = False
    try:
        # On the normal screen, a window that becomes narrower wraps the last frame, and its lines cannot be erased.
        with Live(board.render(console), console=console, screen=True, auto_refresh=False) as live:
            while not (all(fut.done() for fut in runs) and board.finished()):
                for fut in runs:
                    if fut.done():
                        fut.result()  # raises when a leg failed, because its board never finishes
                time.sleep(0.25)
                if stop:
                    raise KeyboardInterrupt
                live.update(board.render(console), refresh=True)
    except KeyboardInterrupt:
        stopped = True
    web.on_backoff = None
    timings = [fut.result()[2] if fut.done() else {} for fut in runs]
    with board.lock:
        results = [(list(rows), timing) for rows, timing in zip(board.rows, timings, strict=True)]
        return results, [e for errs in board.errs for e in errs], stopped
