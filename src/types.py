"""Shared types. Contract between all modules."""
from dataclasses import dataclass
from datetime import date
from typing import Callable, Protocol

import pandas as pd

# Event types (design 4.5). UI must ignore unknown types.
EVENT_TYPES = ("node", "edge", "lead", "agenda", "community", "breadth", "window", "progress", "provisional", "excluded", "done", "error", "quality",
               "story_meta", "curve", "lifecycle", "sources", "network", "market", "budget", "clusters", "matches")
# Exclusion reasons
EXCL_LOW_VOLUME, EXCL_FLAT, EXCL_GAPS, EXCL_NO_DATA = "low_volume", "constant_series", "too_many_gaps", "no_data"


@dataclass(frozen=True)
class Span:
    start: date
    end: date  # inclusive


@dataclass(frozen=True)
class Country:
    code: str      # GDELT/FIPS code as returned by the API
    name: str
    volume: float  # total matching articles over span (used for ordering)


class SourceError(Exception):
    def __init__(self, msg, query=None, country=None, status=None):
        super().__init__(msg)
        self.query, self.country, self.status = query, country, status


class Source(Protocol):
    """Seam. Series frame columns: date (datetime64, UTC, unique, sorted), count (>=0), total (>= count)."""
    def discover(self, query: str, span: Span) -> list[Country]: ...
    def series(self, query: str, country: str, span: Span, priority: int = 1) -> pd.DataFrame: ...


class Clock(Protocol):
    def now(self) -> float: ...
    def sleep(self, seconds: float) -> None: ...


# Transport: (url, params) -> (status, body_text). May raise TimeoutError.
Transport = Callable[[str, dict], "tuple[int, str]"]
