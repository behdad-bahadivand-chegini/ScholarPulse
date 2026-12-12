"""Common types for source plugins."""
from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from scholarpulse.config import SourceConfig
from scholarpulse.sources.http import FetchResult, HttpClient


class ParseError(Exception):
    pass


@dataclass
class RawItem:
    source: str
    source_group: str
    guid: str
    title: str
    url: str
    category: str
    summary: str = ""
    authors: str | None = None
    published_at: datetime | None = None
    arxiv_id: str | None = None
    upvotes: int | None = None
    points: int | None = None
    urgent_hint: bool = False
    # Reminder items must never be merged by URL with each other.
    dedupe_by_url: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class FetchOutcome:
    items: list[RawItem]
    results: list[FetchResult]  # one per HTTP document; validators saved after ingest
    status: int | None
    not_modified: bool
    latency: float
    robots: str


def stable_guid(*parts: str) -> str:
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:20]


class Source(ABC):
    """A source plugin. ``fetch`` does network I/O, ``parse`` is pure."""

    def __init__(self, cfg: SourceConfig, max_summary_chars: int = 3000):
        self.cfg = cfg
        self.max_summary_chars = max_summary_chars

    @property
    def name(self) -> str:
        return self.cfg.name

    @property
    def group(self) -> str:
        return self.cfg.family

    def fetch(self, http: HttpClient, now: datetime, quick: bool = False) -> FetchOutcome:
        res = http.get(self.cfg.url, conditional=not quick, accept=self.accept)
        items = [] if res.not_modified else self.parse(res.content, now)
        return FetchOutcome(
            items=items,
            results=[res],
            status=res.status,
            not_modified=res.not_modified,
            latency=res.latency,
            robots=res.robots.detail if res.robots else "",
        )

    accept: str | None = None

    @abstractmethod
    def parse(self, content: bytes, now: datetime) -> list[RawItem]:
        ...
