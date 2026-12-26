import json
from pathlib import Path
import sqlite3
from urllib.parse import parse_qs

import pytest

from scripts import qqbot_active_report as active


def _report(score, action="观望"):
    return f"""# 2026-12-05 决策仪表盘
市场状态：美股 · 盘前
## 分析结果摘要
⚪ **苹果(AAPL)**: {action} | 评分 {score} | 震荡

## ⚪ 苹果 (AAPL)
> **一句话决策**: 观察量价连续性。
**最新动态**: 苹果公告研发 & 服务。
"""


@pytest.fixture
def fake_telegram(monkeypatch):
    requests = []
    monkeypatch.setenv("DSA_SCHEDULED_REPORT_CHANNEL", "telegram")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "test-token")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "123")
    monkeypatch.delenv("TELEGRAM_MESSAGE_THREAD_ID", raising=False)
    monkeypatch.setattr(active.time, "sleep", lambda _seconds: None)
    failures = set()

    class TelegramConnection:
        def __init__(self, host, *, timeout):
            assert host == "api.telegram.org"

        def request(self, method, path, *, body, headers):
            assert method == "POST"
            assert path == "/bottest-token/sendMessage"
            assert headers["Content-Type"] == "application/x-www-form-urlencoded"
            payload = parse_qs(body.decode())
            assert payload["parse_mode"] == ["HTML"]
            assert "document" not in payload
            requests.append(payload["text"][0])

        def getresponse(self):
            message_id = len(requests)
            response = {
                "ok": True,
                "result": {"message_id": message_id, "chat": {"id": 123, "type": "private"}},
            }

            class Response:
                status = 503 if message_id in failures else 200

                def read(self):
                    return json.dumps(response).encode()

            return Response()

        def close(self):
            pass

    monkeypatch.setattr(active.http.client, "HTTPSConnection", TelegramConnection)
    return requests, failures


def _push(report_path: Path):
    return active.push_scheduled_stock_report(
        report_path, market="us", history_dir=report_path.parent, report_label="美股 · 盘前"
    )


def test_confirmed_pushes_filter_stable_stock_but_show_threshold_and_active_action(
    tmp_path, fake_telegram
):
    messages, _ = fake_telegram
    report = tmp_path / "report_20261205.md"
    for score in (60, 61, 62):
        report.write_text(_report(score), encoding="utf-8")
        assert _push(report)["detail_count"] == 1

    report.write_text(_report(60), encoding="utf-8")
    stable = _push(report)
    assert stable["summary_count"] == 1
    assert stable["detail_count"] == 0
    assert stable["parts"] == 1
    assert "<pre>" in messages[-1] and "AAPL" in messages[-1]
    assert "苹果公告" not in messages[-1]

    report.write_text(_report(66), encoding="utf-8")
    changed = _push(report)
    assert changed["detail_count"] == 1 and changed["parts"] == 2
    assert "苹果公告研发 &amp; 服务" in messages[-1]

    report.write_text(_report(62, "买入"), encoding="utf-8")
    assert _push(report)["detail_count"] == 1


def test_partial_telegram_delivery_never_enters_history(tmp_path, fake_telegram):
    messages, failures = fake_telegram
    failures.add(2)
    report = tmp_path / "report_20261205.md"
    report.write_text(_report(60), encoding="utf-8")
    with pytest.raises(active.TelegramStockDeliveryError) as exc:
        _push(report)
    assert exc.value.message_ids == ["1"]
    assert len(messages) == 2
    for database in tmp_path.glob(".telegram-stock-history-*.sqlite3"):
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT COUNT(*) FROM deliveries").fetchone()[0] == 0
