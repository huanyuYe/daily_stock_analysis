"""Keep the successfully delivered summary signals for Telegram stock reports."""

from __future__ import annotations

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal
import os
from pathlib import Path
import re
import sqlite3
from typing import TYPE_CHECKING, Sequence

from src.report_language import localize_trend_prediction
from src.schemas.decision_action import localize_action_label, normalize_decision_action

if TYPE_CHECKING:
    from scripts.qqbot_passive_report import StockDigest


_PRIOR_PUSHES = 3
_SCORE_THRESHOLD = Decimal("0.10")
_PASSIVE_ACTIONS = {"watch", "hold"}
_MISSING_TRENDS = {"", "-", "—", "n/a", "unknown", "未提供", "未知", "暂无"}
_ALERT_LABELS = {localize_action_label("alert", language) for language in ("zh", "ko")}
_SCORE = re.compile(r"([0-9]+(?:\.[0-9]+)?)(?:\s*(?:%|/\s*100))?")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    market TEXT NOT NULL,
    delivery_key TEXT NOT NULL,
    UNIQUE (market, delivery_key)
);
CREATE TABLE IF NOT EXISTS stock_observations (
    delivery_id INTEGER NOT NULL REFERENCES deliveries(id),
    code TEXT NOT NULL,
    action TEXT,
    trend TEXT,
    score TEXT,
    PRIMARY KEY (delivery_id, code)
);
CREATE INDEX IF NOT EXISTS stock_observations_code_delivery
    ON stock_observations (code, delivery_id DESC);
"""


@dataclass(frozen=True)
class _Summary:
    action: str | None
    trend: str | None
    score: Decimal | None

    @classmethod
    def from_digest(cls, digest: StockDigest) -> _Summary:
        # Use the rendered recommendation and trend labels as structured summary signals.
        trend = " ".join(localize_trend_prediction(digest.trend, "en").casefold().split())
        if trend == "range-bound":
            trend = "sideways"
        advice = digest.action.strip()
        action = "alert" if advice in _ALERT_LABELS else normalize_decision_action(advice)
        match = _SCORE.fullmatch(digest.score.strip())
        score = Decimal(match.group(1)) if match else None
        return cls(
            action,
            trend if trend not in _MISSING_TRENDS else None,
            score if score is not None and 0 <= score <= 100 else None,
        )


def _detail_reason(current: _Summary, previous: Sequence[_Summary]) -> str | None:
    if current.action and current.action not in _PASSIVE_ACTIONS:
        return "明确操作或风险信号"
    if len(previous) < _PRIOR_PUSHES:
        return "历史推送不足 3 次"
    if any(s.action is None or s.score is None for s in (current, *previous)):
        return "摘要或评分缺项"
    if any(s.action != current.action for s in previous):
        return "操作建议变化"
    if any(s.trend != current.trend for s in previous):
        return "趋势判断变化"
    for baseline in previous:
        if current.score is None or baseline.score is None:
            continue
        change = abs(current.score - baseline.score)
        if change and change >= baseline.score * _SCORE_THRESHOLD:
            return "评分变化达到 10%"
    return None


class StockPushHistory:
    """One SQLite file per destination. Each market and symbol has its own history."""

    def __init__(self, path: Path):
        self.path = path

    def detail_reasons(
        self,
        market: str,
        digests: Sequence[StockDigest],
        *,
        delivery_key: str | None = None,
    ) -> dict[str, str]:
        """Select stock cards using earlier confirmed deliveries for each symbol."""
        past = self._previous(market, digests, delivery_key)
        reasons = {}
        for digest in digests:
            reason = _detail_reason(_Summary.from_digest(digest), past.get(digest.code, ()))
            if reason:
                reasons[digest.code] = reason
        return reasons

    def _previous(
        self, market: str, digests: Sequence[StockDigest], delivery_key: str | None
    ) -> dict[str, list[_Summary]]:
        if not self.path.exists():
            return {}
        past = {}
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(_SCHEMA)
            db.execute("BEGIN")
            # Exclude this delivery and subsequent records when re-evaluating a prior push.
            saved = db.execute(
                "SELECT id FROM deliveries WHERE market = ? AND delivery_key = ?",
                (market, delivery_key),
            ).fetchone()
            cutoff = saved[0] if saved else None
            for digest in digests:
                rows = db.execute(
                    """
                    SELECT s.action, s.trend, s.score
                      FROM stock_observations s JOIN deliveries d ON d.id = s.delivery_id
                     WHERE d.market = ? AND s.code = ? AND (? IS NULL OR d.id < ?)
                     ORDER BY d.id DESC LIMIT ?
                    """,
                    (market, digest.code.upper(), cutoff, cutoff, _PRIOR_PUSHES),
                )
                past[digest.code] = [
                    _Summary(action, trend, Decimal(score) if score is not None else None)
                    for action, trend, score in rows
                ]
        return past

    def record_delivery(
        self, market: str, delivery_key: str, digests: Sequence[StockDigest]
    ) -> None:
        """Record the summary of each symbol after the entire delivery is confirmed."""
        if not delivery_key or not digests:
            raise ValueError("A confirmed delivery requires a key and stock summaries")
        summaries = {digest.code.upper(): _Summary.from_digest(digest) for digest in digests}
        if len(summaries) != len(digests):
            raise ValueError("A confirmed delivery contains duplicate stock codes")

        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(_SCHEMA)
            with db:
                delivery = db.execute(
                    "INSERT INTO deliveries (market, delivery_key) VALUES (?, ?) "
                    "ON CONFLICT(market, delivery_key) DO NOTHING",
                    (market, delivery_key),
                )
                if not delivery.rowcount:
                    return
                db.executemany(
                    "INSERT INTO stock_observations (delivery_id, code, action, trend, score) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        (
                            delivery.lastrowid, code, s.action, s.trend,
                            str(s.score) if s.score is not None else None,
                        )
                        for code, s in summaries.items()
                    ),
                )
