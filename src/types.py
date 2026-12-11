"""Shared types."""
from dataclasses import dataclass
from datetime import date

# Event types a story job can emit. The UI ignores unknown types.
EVENT_TYPES = ("story_meta", "curve", "lifecycle", "sources", "network", "market", "budget", "clusters", "matches", "progress", "done", "error")


@dataclass(frozen=True)
class Span:
    start: date
    end: date  # inclusive


class SourceError(Exception):
    def __init__(self, msg, query=None, country=None, status=None):
        super().__init__(msg)
        self.query, self.country, self.status = query, country, status
