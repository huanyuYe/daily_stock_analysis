"""Read scheduled DSA recommendations for point-in-time research.

The phase archive is the published decision. Its filesystem timestamp records
availability, not the date in its filename (US reports cross midnight in China).
Older installations only persisted individual decisions. Those are labelled
separately, with their actual creation time and no claim of message delivery.
"""

from __future__ import annotations

import json
import logging
import math
import sqlite3
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from data_provider.base import normalize_stock_code
from src.core.trading_calendar import MARKET_TIMEZONE, get_market_for_stock
from src.schemas.decision_action import normalize_decision_action
from src.services.cross_market_theme_service import parse_report_decisions


logger = logging.getLogger(__name__)
_ZONES = {market: ZoneInfo(MARKET_TIMEZONE[market]) for market in ("cn", "hk", "us")}
_PHASES = ("premarket", "intraday", "postmarket")
_Slot = tuple[str, date, str]


def _score(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        score = float(value)
    except (TypeError, ValueError):
        return None
    return score if math.isfinite(score) and 0 <= score <= 100 else None


def _anchor_price(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        evidence = json.loads(raw)
        value = evidence.get("current_price") if isinstance(evidence, dict) else None
        if isinstance(value, bool):
            return None
        price = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _symbol(value: str, market: str) -> str | None:
    code = normalize_stock_code(value.strip().upper())
    if market == "hk" and code.isdigit() and len(code) <= 5:
        code = f"HK{code.zfill(5)}"
    return code if get_market_for_stock(code) == market else None


def _archives(root: Path, cutoff: datetime) -> dict[_Slot, tuple[datetime, Path]]:
    """Resolve one phase file per exchange day, without reading future content."""
    files = {}
    for market, zone in _ZONES.items():
        for phase in _PHASES:
            # The root copy is overwritten after each A-share run.
            directory = root / market / phase
            for path in sorted(directory.glob("report_????????.md")):
                if path.is_symlink() or not path.is_file() or not path.stem[7:].isdigit():
                    continue
                published = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                slot = market, published.astimezone(zone).date(), phase
                # A later retry can have a different host date (US hours).
                # Only supersede a visible edition once the retry is available.
                # Keep future-only slots reserved to suppress partial CLI rows.
                previous = files.get(slot)
                if previous and (published > cutoff or published <= previous[0] <= cutoff):
                    continue
                files[slot] = published, path
    return files


def _database_signals(database: Path, cutoff: datetime, archives: dict) -> dict:
    """Keep the last scheduled decision per exchange day, phase and instrument."""
    decisions = {}
    # DatabaseManager performs schema setup and maintenance on startup. Replay
    # must never run them, and must not depend on subsequently updated statuses.
    with closing(sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decision_signals'").fetchone():
            logger.warning("No decision_signals table, using phase archives only")
            return decisions
        rows = db.execute(
            """
            SELECT market, stock_code, stock_name, market_phase, created_at,
                   action, score, horizon, decision_profile, evidence_json
              FROM decision_signals
             WHERE source_type = 'analysis' AND trigger_source = 'cli'
             ORDER BY created_at, id
            """
        )
        for row in rows:
            market = row["market"]
            phase = row["market_phase"]
            if phase in ("lunch_break", "closing_auction"):
                phase = "intraday"
            if market not in _ZONES or phase not in _PHASES:
                continue
            try:
                timestamp = datetime.fromisoformat(row["created_at"])
            except (TypeError, ValueError):
                logger.warning("Skipping a decision with no valid creation time")
                continue
            # DecisionSignalRecord uses utc_naive_now, unlike AnalysisHistory.
            if timestamp.tzinfo is None:
                timestamp = timestamp.replace(tzinfo=timezone.utc)
            timestamp = timestamp.astimezone(timezone.utc)
            slot = market, timestamp.astimezone(_ZONES[market]).date(), phase
            if timestamp > cutoff or (slot in archives and timestamp > archives[slot][0]):
                continue
            code = _symbol(row["stock_code"], market)
            action = normalize_decision_action(row["action"])
            if not code or not action:
                continue
            decisions[slot, code] = {
                "market": market, "code": code, "name": row["stock_name"] or code,
                "as_of": timestamp.isoformat(), "action": action,
                "score": _score(row["score"]), "phase": phase,
                "source": "decision_signals", "horizon": row["horizon"] or None,
                "strategy": row["decision_profile"] or "report",
                "anchor_price": _anchor_price(row["evidence_json"]),
            }
    return decisions


def load_signals(
    reports_dir: Path, *, as_of: datetime, database: Path | None = None
) -> list[dict]:
    """Read scheduled recommendations available by a timezone-aware cutoff.

    A phase file supersedes the whole corresponding CLI run, including retries
    and partial results. Never expose its individual rows before publication.
    Borrow horizon and profile only from matching decisions already available
    then. Database-only observations cover phases missing from old archives.
    """
    if as_of.utcoffset() is None:
        raise ValueError("as_of must include a timezone")
    cutoff = as_of.astimezone(timezone.utc)
    archives = _archives(reports_dir, cutoff)
    decisions = _database_signals(database, cutoff, archives) if database is not None else {}
    signals = [row for (slot, _), row in decisions.items() if slot not in archives]
    for slot, (published, path) in archives.items():
        if published > cutoff:
            continue
        market, _, phase = slot
        summaries = parse_report_decisions(path.read_text(encoding="utf-8"))
        if published != datetime.fromtimestamp(path.stat().st_mtime, timezone.utc):
            raise RuntimeError(f"Report changed during replay: {path.name}")
        if not summaries:
            logger.warning("No stock summaries in %s/%s/%s", market, phase, path.name)
        seen = set()
        for summary in summaries.values():
            code = _symbol(summary["code"], market)
            action = normalize_decision_action(summary["action"])
            if not code or not action or code in seen:
                continue
            seen.add(code)
            score = _score(summary["score"])
            original = decisions.get((slot, code), {})
            if original.get("action") != action or original.get("score") != score:
                original = {}
            signals.append({
                "market": market, "code": code, "name": summary["name"] or code,
                "as_of": published.isoformat(), "action": action,
                "score": score, "phase": phase, "source": "archive",
                "horizon": original.get("horizon"), "strategy": original.get("strategy", "report"),
                "anchor_price": original.get("anchor_price"),
            })
    return sorted(signals, key=lambda row: (row["as_of"], row["market"], row["code"], row["phase"]))
