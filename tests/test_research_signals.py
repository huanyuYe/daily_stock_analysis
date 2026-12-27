"""Point-in-time constraints for the scheduled research feed."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

from src.services.research_signals import load_signals


PUBLISHED = datetime(2026, 12, 1, 8, tzinfo=timezone.utc)


def _report(root, market, phase, published=PUBLISHED, rows=None):
    directory = root / market / phase
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "report_20261201.md"
    path.write_text("## 分析结果摘要\n" + "\n".join(
        rows or ["⚪ **样本(600000)**: 观望 | 评分 58 | 震荡"]
    ), encoding="utf-8")
    os.utime(path, (published.timestamp(), published.timestamp()))
    return path


def _database(root, rows):
    path = root / "stock analysis.db"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("""
            CREATE TABLE decision_signals (
                id INTEGER PRIMARY KEY, stock_code TEXT, market TEXT, market_phase TEXT,
                action TEXT, score INTEGER, created_at TEXT, horizon TEXT,
                stock_name TEXT, decision_profile TEXT, source_type TEXT, trigger_source TEXT,
                evidence_json TEXT, status TEXT
            )
        """)
        for item in rows:
            fields = {
                "stock_code": "600000", "market": "cn", "market_phase": "postmarket",
                "action": "watch", "score": 58, "created_at": "2026-12-01 07:59:00",
                "horizon": "3d", "stock_name": "样本", "decision_profile": "balanced",
                "source_type": "analysis", "trigger_source": "cli",
                "evidence_json": json.dumps({"current_price": 53.2}), "status": "expired",
                **item,
            }
            db.execute(
                f"INSERT INTO decision_signals({','.join(fields)}) VALUES({','.join('?' for _ in fields)})",
                tuple(fields.values()),
            )
    return path


def test_archive_wins_without_leaking_partial_or_later_results(tmp_path):
    archive = _report(tmp_path, "cn", "postmarket")
    (tmp_path / archive.name).write_bytes(archive.read_bytes())
    database = _database(tmp_path, [
        {"action": "sell", "created_at": "2026-12-01 07:55:00"},
        {"stock_code": "600001"},
        {},
        {"action": "buy", "created_at": "2026-12-01 08:05:00"},
    ])
    before = database.read_bytes()
    assert load_signals(tmp_path, as_of=PUBLISHED - timedelta(seconds=1), database=database) == []
    assert load_signals(tmp_path, as_of=PUBLISHED + timedelta(hours=1), database=database) == [{
        "market": "cn", "name": "样本", "code": "600000", "action": "watch",
        "score": 58, "as_of": PUBLISHED.isoformat(), "phase": "postmarket",
        "strategy": "balanced", "source": "archive", "horizon": "3d", "anchor_price": 53.2,
    }]
    assert database.read_bytes() == before


@pytest.mark.parametrize("row", [{"action": "sell"}, {"score": 90}, {"created_at": "2026-12-01 08:00:01"}])
def test_mismatched_decision_never_supplies_a_price_or_horizon(tmp_path, row):
    _report(tmp_path, "cn", "postmarket")
    db = _database(tmp_path, [row])
    signal, = load_signals(tmp_path, as_of=PUBLISHED + timedelta(hours=1), database=db)
    assert signal["action"] == "watch"
    assert signal["horizon"] is signal["anchor_price"] is None


def test_archive_only_uses_the_summary_and_ignores_other_markets_and_unknown_advice(tmp_path):
    _report(tmp_path, "hk", "intraday", rows=[
        "⚪ **示例(700.HK)**: 持有 | 评分 55 | ",
        "⚪ **其他(HK09988)**: 减仓 | 信心 25 | 偏空",
        "⚪ **错误(600000)**: 买入 | 评分 70 | 上行",
        "⚪ **未知(HK00003)**: 待定 | 评分 50 | 震荡",
    ])
    _report(tmp_path, "cn", "premarket", published=PUBLISHED + timedelta(days=1))
    signals = load_signals(tmp_path, as_of=PUBLISHED)
    assert [(s["code"], s["action"]) for s in signals] == [("HK00700", "hold"), ("HK09988", "reduce")]
    assert all(s["source"] == "archive" and s["anchor_price"] is None for s in signals)


def test_db_only_uses_utc_and_keeps_expired_cli_signals_but_not_future_or_manual(tmp_path):
    db = _database(tmp_path, [
        {"action": "sell", "created_at": "2026-12-01 07:58:00"},
        {"action": "reduce", "market_phase": "lunch_break", "horizon": "intraday"},
        {"action": "buy"},
        {"action": "sell", "created_at": "2026-12-01 08:01:00"},
        {"action": "buy", "trigger_source": "manual_portfolio", "stock_code": "600001"},
        {"action": "buy", "source_type": "alert", "stock_code": "600002"},
    ])
    signals = load_signals(tmp_path, as_of=PUBLISHED.astimezone(timezone(timedelta(hours=8))), database=db)
    assert [(s["phase"], s["action"]) for s in signals] == [("intraday", "reduce"), ("postmarket", "buy")]
    assert all(s["source"] == "decision_signals" and s["as_of"] == "2026-12-01T07:59:00+00:00" for s in signals)


def test_us_archive_matches_decisions_across_utc_midnight_by_new_york_day(tmp_path):
    publication = datetime(2026, 12, 1, 0, 5, tzinfo=timezone.utc)
    _report(tmp_path, "us", "postmarket", publication, rows=["⚪ **Test(AAPL)**: 观望 | 评分 58 | 震荡"])
    db = _database(tmp_path, [{"stock_code": "aapl", "market": "us", "created_at": "2026-11-30 23:57:00"}])
    signal, = load_signals(tmp_path, as_of=publication, database=db)
    assert signal["as_of"] == publication.isoformat()
    assert signal["code"] == "AAPL" and signal["horizon"] == "3d" and signal["anchor_price"] == 53.2


def test_later_us_retry_does_not_erase_a_visible_report_before_cutoff(tmp_path):
    first = datetime(2026, 12, 1, 5, 30, tzinfo=timezone.utc)
    last = first + timedelta(hours=16)
    path = _report(tmp_path, "us", "postmarket", first, rows=["⚪ **样本(AAPL)**: 观望 | 评分 51 | 震荡"])
    retry = path.with_name("report_20261202.md")
    retry.write_text("⚪ **样本(AAPL)**: 卖出 | 评分 13 | 看空", encoding="utf-8")
    os.utime(retry, (last.timestamp(), last.timestamp()))
    assert [s["action"] for s in load_signals(tmp_path, as_of=first)] == ["watch"]
    assert [s["action"] for s in load_signals(tmp_path, as_of=last)] == ["sell"]


@pytest.mark.parametrize("evidence", ["{", "[]", '{"current_price":0}', '{"current_price":true}', '{"current_price":"inf"}'])
def test_unavailable_quote_cannot_be_used_as_an_anchor(tmp_path, evidence):
    db = _database(tmp_path, [{"evidence_json": evidence}])
    signal, = load_signals(tmp_path, as_of=PUBLISHED, database=db)
    assert signal["anchor_price"] is None


def test_require_explicit_cutoff_and_never_create_missing_databases(tmp_path):
    with pytest.raises(ValueError, match="timezone"):
        load_signals(tmp_path, as_of=PUBLISHED.replace(tzinfo=None))
    missing = tmp_path / "missing.db"
    with pytest.raises(sqlite3.OperationalError):
        load_signals(tmp_path, as_of=PUBLISHED, database=missing)
    assert not missing.exists()
