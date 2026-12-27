"""Private receipts, isolated from the stock report history and keyed by destination."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Protocol
import time

from .messages import Page
from .models import Article, BEIJING
from .ranking import Previous


class Sender(Protocol):
    def send_html(self, text: str, *, reply_to: int | None = None) -> int: ...


class Ledger:
    """The scheduler holds one job lock from reading history through saving receipts."""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(path)
        with self.db:
            self.db.execute(
                "CREATE TABLE IF NOT EXISTS pages (batch TEXT, part INTEGER, window TEXT, sent TEXT, "
                "articles TEXT, message INTEGER, PRIMARY KEY(batch,part))"
            )

    def close(self):
        self.db.close()

    def history(self, now: datetime) -> list[Previous]:
        cutoff = (now.astimezone(BEIJING) - timedelta(days=7)).isoformat()
        prior = []
        for sent, message, raw in self.db.execute(
            "SELECT sent, message, articles FROM pages WHERE sent >= ? OR message IS NULL", (cutoff,)
        ):
            for row in json.loads(raw):
                row["published"] = datetime.fromisoformat(row["published"])
                row["tags"] = tuple(row["tags"])
                prior.append(Previous(Article(**row), datetime.fromisoformat(sent), message))
        return prior

    def status(self, window: str) -> dict:
        rows = self.db.execute(
            "SELECT batch, message FROM pages WHERE window = ? ORDER BY sent, part", (window,)
        ).fetchall()
        return {"window": window, "digest": any(batch == window for batch, _ in rows),
                "message_ids": [mid for _, mid in rows if mid],
                "pending": [batch for batch, mid in rows if not mid]}

    def deliver(self, sender: Sender, pages: list[Page], now: datetime,
                window: str, batch: str) -> list[int]:
        stamp = now.astimezone(BEIJING)
        cutoff = (stamp - timedelta(days=30)).isoformat()
        ids = []
        if self.db.execute("SELECT 1 FROM pages WHERE batch = ?", (batch,)).fetchone():
            raise RuntimeError("Batch already claimed. Check the recorded receipts.")
        for index, page in enumerate(pages):
            if index:
                time.sleep(1.05)
            raw = json.dumps([asdict(s.article) for s in page.stories], default=str, ensure_ascii=False)
            with self.db:
                self.db.execute("DELETE FROM pages WHERE sent < ? AND message IS NOT NULL", (cutoff,))
                count, regular = self.db.execute(
                    "SELECT count(*), max(batch = window) FROM pages WHERE window = ?", (window,)
                ).fetchone()
                # Leave at least one slot for the bulletin even during an alert burst.
                if count >= (9 if batch == window or regular else 8):
                    raise RuntimeError("Telegram news window limit reached")
                self.db.execute("INSERT INTO pages VALUES(?,?,?,?,?,NULL)",
                                (batch, index, window, stamp.isoformat(), raw))
            receipt = sender.send_html(page.text, reply_to=page.reply_to)
            if type(receipt) is not int or receipt <= 0:
                raise RuntimeError("Unconfirmed Telegram receipt")
            with self.db:
                self.db.execute("UPDATE pages SET message = ? WHERE batch = ? AND part = ?",
                                (receipt, batch, index))
            ids.append(receipt)
        return ids
