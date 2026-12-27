"""Wrapper and systemd schedule contracts for cross-market theme reports."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.trading_calendar import MarketPhase
from scripts.run_cross_market_theme_report import (
    load_report_watchlist,
    main,
    run_and_push,
)


class _Service:
    def __init__(self, result):
        self.result = dict(result)
        self.calls = []

    def generate(self, phase, watchlist):
        self.calls.append((phase, list(watchlist)))
        return dict(self.result)


def test_watchlist_union_is_limited_to_a_and_hk_targets():
    with patch(
        "scripts.run_cross_market_theme_report.get_config",
        return_value=SimpleNamespace(stock_list=["HK00700", "002409", "MSFT"]),
    ):
        watchlist, status = load_report_watchlist(
            portfolio_loader=lambda: ["AAPL", "HK09988", "600089"]
        )

    assert watchlist == ["HK09988", "600089", "HK00700", "002409"]
    assert status["a_hk_count"] == 4


def test_script_entrypoint_bootstraps_project_import_path():
    script = (
        Path(__file__).resolve().parents[1]
        / "scripts"
        / "run_cross_market_theme_report.py"
    )
    environment = dict(os.environ)
    environment.pop("PYTHONPATH", None)
    with tempfile.TemporaryDirectory() as tmpdir:
        completed = subprocess.run(
            [sys.executable, str(script), "--help"],
            cwd=tmpdir,
            env=environment,
            check=False,
            capture_output=True,
            text=True,
            timeout=30,
        )

    assert completed.returncode == 0, completed.stderr
    assert "--phase" in completed.stdout
    assert "hk-close" in completed.stdout


def test_wrapper_pushes_only_fresh_generated_content():
    service = _Service(
        {
            "success": True,
            "skipped": False,
            "phase": "morning",
            "report": "/tmp/report.md",
            "snapshot": "/tmp/report.json",
            "content": "# 主线报告",
        }
    )
    pushed = []
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        result = run_and_push(
            "morning",
            now=datetime(2026, 12, 24, 9, 25),
            project_root=root,
            reports_root=root / "reports",
            output_root=root / "output",
            service=service,
            watchlist_loader=lambda: (["HK00700"], {"configured_count": 1}),
            pusher=lambda content: pushed.append(content) or {"success": True},
        )

    assert service.calls == [("morning", ["HK00700"])]
    assert pushed == ["# 主线报告"]
    assert result["within_target_duration"] is True
    assert "content" not in result


def test_wrapper_does_not_push_a_skipped_report():
    service = _Service(
        {
            "success": True,
            "skipped": True,
            "phase": "close",
            "reason": "same_day_morning_snapshot_required",
        }
    )
    pushed = []
    result = run_and_push(
        "close",
        now=datetime(2026, 12, 24, 16, 50),
        project_root=Path("/tmp/project"),
        reports_root=Path("/tmp/project/reports"),
        output_root=Path("/tmp/project/output"),
        service=service,
        watchlist_loader=lambda: (["HK00700"], {}),
        pusher=lambda content: pushed.append(content) or {"success": True},
    )

    assert result["skipped"] is True
    assert result["success"] is False
    assert result["operational_status"] == "blocked_missing_dependency"
    assert pushed == []


@pytest.mark.parametrize("trigger,when,reason", [
    ("morning", "2027-01-01T09:25", "non_trading_day"),
    ("close", "2027-01-01T16:50", "non_trading_day"),
    ("hk-close", "2027-01-01T17:05", "non_trading_day"),
    ("close", "2027-02-10T16:50", "awaiting_hk_postmarket"),
    ("hk-close", "2027-02-10T15:59", "before_market_close"),
    ("hk-close", "2027-02-05T11:59", "before_market_close"),
    ("morning", "2027-02-05T12:01", "already_closed"),
    ("close", "2026-12-24T13:00", "before_market_close"),
])
def test_non_applicable_trigger_does_not_read_holdings_or_publish(tmp_path, trigger, when, reason):
    result = run_and_push(
        trigger, now=datetime.fromisoformat(when),
        project_root=tmp_path, reports_root=tmp_path, output_root=tmp_path,
        watchlist_loader=lambda: pytest.fail("unexpected portfolio query"),
        pusher=lambda _: pytest.fail("unexpected delivery"),
    )
    assert result["reason"] == reason and result["success"] and result["skipped"]
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("day,owner", [
    ("2026-12-24", "close"),  # CN full session and HK half day
    ("2026-12-25", "close"),  # CN only
    ("2026-12-28", "close"),  # both exchanges trading
    ("2027-02-05", "hk-close"),  # HK half day only
    ("2027-02-10", "hk-close"),  # HK full session only
])
def test_morning_and_exactly_one_close_per_session(tmp_path, day, owner):
    service = _Service({"success": True, "skipped": False, "content": "theme"})
    pushed = []

    def run(trigger, clock):
        return run_and_push(
            trigger, now=datetime.fromisoformat(f"{day}T{clock}"),
            project_root=tmp_path, reports_root=tmp_path, output_root=tmp_path,
            service=service, watchlist_loader=lambda: (["HK00700", "002409"], {}),
            pusher=lambda body: pushed.append(body) or {"success": True},
        )

    assert not run("morning", "09:25")["skipped"]
    assert run("close", "16:50")["skipped"] == (owner != "close")
    assert run("hk-close", "17:42")["skipped"] == (owner != "hk-close")
    assert run(owner, "18:15")["reason"] == "already_delivered"
    assert [phase for phase, codes in service.calls] == ["morning", "close"]
    assert pushed == ["theme", "theme"]


def test_hk_restart_does_not_resend_after_uncertain_delivery(tmp_path):
    service = _Service({"success": True, "skipped": False, "content": "theme"})

    def run(push_enabled):
        return run_and_push(
            "hk-close", now=datetime(2027, 2, 5, 17, 45),
            project_root=tmp_path, reports_root=tmp_path, output_root=tmp_path,
            service=service, watchlist_loader=lambda: (["HK00700"], {}),
            pusher=lambda _: {"success": False}, push_enabled=push_enabled,
        )

    assert run(False)["delivery"] is None
    with pytest.raises(RuntimeError, match="not confirmed"):
        run(True)
    with pytest.raises(RuntimeError, match="Verify prior theme delivery"):
        run(True)
    assert len(service.calls) == 2


def test_unknown_calendar_blocks_delivery(tmp_path):
    with patch("scripts.run_cross_market_theme_report.infer_market_phase", return_value=MarketPhase.UNKNOWN):
        result = run_and_push(
            "morning", project_root=tmp_path, reports_root=tmp_path, output_root=tmp_path,
            watchlist_loader=lambda: pytest.fail("unexpected portfolio query"),
        )
    assert not result["success"] and result["reason"] == "market_calendar_unavailable"


def test_cli_returns_nonzero_for_missing_required_upstream_report():
    with patch(
        "scripts.run_cross_market_theme_report.parse_args",
        return_value=SimpleNamespace(
            phase="morning",
            project_root=Path("/tmp/project"),
            reports_root=Path("/tmp/project/reports"),
            output_root=Path("/tmp/project/output"),
            target_duration=1200,
            no_push=False,
        ),
    ), patch(
        "scripts.run_cross_market_theme_report.run_and_push",
        return_value={
            "success": False,
            "skipped": True,
            "reason": "fresh_us_postmarket_report_required",
        },
    ):
        assert main() == 2


def test_timers_run_twice_in_shanghai_timezone_and_wait_for_shared_lock():
    scripts = Path(__file__).resolve().parents[1] / "scripts"
    morning = (scripts / "daily-stock-analysis-cross-market-theme-morning.timer").read_text(
        encoding="utf-8"
    )
    close = (scripts / "daily-stock-analysis-cross-market-theme-close.timer").read_text(
        encoding="utf-8"
    )
    service = (scripts / "daily-stock-analysis-cross-market-theme@.service").read_text(
        encoding="utf-8"
    )

    assert "09:25:00 Asia/Shanghai" in morning
    assert "16:50:00 Asia/Shanghai" in close
    assert "--phase %i --target-duration 1200" in service
    assert "flock -w 1200 /run/lock/daily-stock-analysis-qqbot-active.lock" in service
    hooks = list(scripts.glob("*@*.service.d/95-hk-close-validation.conf"))
    assert [hook.parent.name for hook in hooks] == ["daily-stock-analysis-qqbot-market@hk-postmarket.service.d"]
    assert "OnSuccess=daily-stock-analysis-cross-market-theme@hk-close.service" in hooks[0].read_text()
