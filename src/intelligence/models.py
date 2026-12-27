"""Values exchanged by feed adapters. No database or notification imports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class Article:
    source: str
    title: str
    url: str
    published: datetime
    summary: str = ""
    tags: tuple[str, ...] = ()
    event_id: str = ""
    urgent: bool = False
    date_only: bool = False
    primary: bool = False
    kind: str = "feed"

    def __post_init__(self):
        if self.published.utcoffset() is None:
            raise ValueError("An article must have an explicit time zone")


@dataclass(frozen=True)
class SourceResult:
    source: str
    items: tuple[Article, ...]
    error: str = ""
