"""Registry of sources: the SOURCE of every source.py here or in airlines/."""

import importlib
from pathlib import Path

from .base import AWARD, DEEP, FARE


def _discover():
    files = [path.relative_to(root) for root in __path__ for path in Path(root).rglob("source.py")]
    names = [".".join([__name__, *path.with_suffix("").parts]) for path in files]
    found = [importlib.import_module(name).SOURCE for name in names]
    order = [FARE, DEEP, AWARD]
    return {s.name: s for s in sorted(found, key=lambda s: (order.index(s.kind), s.name))}


SOURCES = _discover()
