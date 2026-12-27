"""Contracts for HK/US phase-specific QQ scheduled analysis."""

from __future__ import annotations

import os
import json
import subprocess
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.run_market_and_push_qq import (
    _already_delivered,
    filter_market_stock_codes,
    parse_profile,
    run_and_push,
)
from src.core.trading_calendar import infer_market_phase
from src.notification import NotificationService


def _foreign_report(code: str = "AAPL", *additional_codes: str) -> str:
    codes = (code, *additional_codes)
    lines = [
            "# 🎯 2026-07-31 决策仪表盘",
            "",
            f"> 共分析 **{len(codes)}** 只股票",
            "市场状态：美股 · 盘前",
            "## 📊 分析结果摘要",
    ]
    lines.extend(
        f"⚪ **苹果({item})**: 观望 | 评分 55 | 震荡"
        for item in codes
    )
    lines.extend(["", "---"])
    for item in codes:
        lines.extend(
            [
                "",
                f"## ⚪ 苹果 ({item})",
                "",
                "**💭 舆情情绪**: 中性。",
                "**📊 业绩预期**: 等待确认。",
                "**📢 最新动态**: 暂无重大事件。",
                "",
                "> **一句话决策**: 等待常规交易时段确认。",
            ]
        )
    return "\n".join(lines)


class MarketQQScheduleTest(unittest.TestCase):
    def test_profiles_are_limited_to_hk_and_us(self):
        profile = parse_profile("us-premarket")
        self.assertEqual(profile.market, "us")
        self.assertEqual(profile.phase, "premarket")
        with self.assertRaisesRegex(ValueError, "profile must be"):
            parse_profile("uk-premarket")

    def test_script_entrypoint_bootstraps_project_import_path(self):
        script = (
            Path(__file__).resolve().parents[1]
            / "scripts"
            / "run_market_and_push_qq.py"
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

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("--profile", completed.stdout)

    def test_market_filter_keeps_only_target_futu_holdings(self):
        holdings = ["600519", "HK00700", "AAPL", "MSFT", "HK09988"]

        self.assertEqual(
            filter_market_stock_codes(holdings, "hk"),
            ["HK00700", "HK09988"],
        )
        self.assertEqual(
            filter_market_stock_codes(holdings, "us"),
            ["AAPL", "MSFT"],
        )

    def test_run_uses_read_only_holdings_and_pushes_only_fresh_target_report(self):
        profile = parse_profile("us-premarket")
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            reports_dir = project_root / "reports" / "us" / "premarket"
            captured: dict[str, object] = {}

            def runner(command, **kwargs):
                captured["command"] = command
                captured["env"] = kwargs["env"]
                reports_dir.mkdir(parents=True, exist_ok=True)
                (reports_dir / "report_20260731.md").write_text(
                    _foreign_report(),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(
                    command,
                    0,
                    "earnings/options fetch failed: Too Many Requests",
                    "SEC submissions failed: timeout",
                )

            pushed: list[str] = []
            result = run_and_push(
                profile,
                project_root=project_root,
                reports_dir=reports_dir,
                timeout_seconds=60,
                portfolio_loader=lambda: ["600519", "HK00700", "AAPL"],
                watchlist_loader=lambda: [],
                market_phase_loader=lambda _market: "premarket",
                command_runner=runner,
                pusher=lambda content: pushed.append(content) or {"success": True},
            )
            manifest_path = Path(result["run_manifest"])
            manifest_exists = manifest_path.is_file()
            manifest_payload = json.loads(manifest_path.read_text(encoding="utf-8"))

        self.assertTrue(result["success"])
        self.assertEqual(result["stock_count"], 1)
        self.assertEqual(result["portfolio_stock_count"], 1)
        self.assertEqual(result["watchlist_stock_count"], 0)
        self.assertIn("--stocks", captured["command"])
        self.assertIn("AAPL", captured["command"])
        self.assertNotIn("HK00700", captured["command"])
        self.assertIn("--analysis-phase", captured["command"])
        self.assertIn("premarket", captured["command"])
        self.assertEqual(captured["env"]["MARKET_REVIEW_REGION"], "us")
        self.assertEqual(captured["env"]["REPORTS_DIR"], str(reports_dir))
        self.assertEqual(len(pushed), 1)
        self.assertTrue(pushed[0].startswith("# 美股 · 盘前分析"))
        self.assertIn("AAPL", pushed[0])
        self.assertEqual(result["report_coverage"]["status"], "complete")
        self.assertTrue(manifest_exists)
        self.assertEqual(manifest_payload["delivery"]["status"], "delivered")
        self.assertTrue(result["within_target_duration"])
        self.assertEqual(result["target_duration_seconds"], 20 * 60)
        self.assertEqual(result["upstream_diagnostics"]["earnings_options_failed"], 1)
        self.assertEqual(result["upstream_diagnostics"]["sec_failed"], 1)
        self.assertGreaterEqual(result["upstream_diagnostics"]["rate_limit"], 1)

    def test_no_target_holdings_skips_without_analysis_or_push(self):
        calls: list[str] = []
        result = run_and_push(
            parse_profile("hk-intraday"),
            project_root=Path("/tmp/project"),
            reports_dir=Path("/tmp/reports"),
            timeout_seconds=60,
            portfolio_loader=lambda: ["AAPL"],
            watchlist_loader=lambda: [],
            market_phase_loader=lambda _market: "intraday",
            command_runner=lambda *args, **kwargs: calls.append("analysis"),
            pusher=lambda content: calls.append("push"),
        )

        self.assertTrue(result["skipped"])
        self.assertEqual(calls, [])

    def test_non_trading_day_skips_before_reading_futu_portfolio(self):
        portfolio_loader = Mock(side_effect=AssertionError("must not query Futu"))
        result = run_and_push(
            parse_profile("hk-premarket"),
            project_root=Path("/tmp/project"),
            reports_dir=Path("/tmp/reports"),
            timeout_seconds=60,
            portfolio_loader=portfolio_loader,
            watchlist_loader=Mock(side_effect=AssertionError("must not read watchlist")),
            market_phase_loader=lambda _market: "non_trading",
            command_runner=Mock(side_effect=AssertionError("must not run")),
            pusher=Mock(side_effect=AssertionError("must not push")),
        )

        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "non_trading_day")
        portfolio_loader.assert_not_called()

    def test_unknown_calendar_state_fails_closed_before_analysis(self):
        result = run_and_push(
            parse_profile("us-intraday"),
            project_root=Path("/tmp/project"),
            reports_dir=Path("/tmp/reports"),
            timeout_seconds=60,
            portfolio_loader=Mock(side_effect=AssertionError("must not query Futu")),
            watchlist_loader=Mock(side_effect=AssertionError("must not read watchlist")),
            market_phase_loader=lambda _market: "unknown",
            command_runner=Mock(side_effect=AssertionError("must not run")),
            pusher=Mock(side_effect=AssertionError("must not push")),
        )

        self.assertTrue(result["skipped"])
        self.assertEqual(result["reason"], "market_calendar_unavailable")

    def test_run_unions_futu_holdings_with_configured_watchlist(self):
        profile = parse_profile("hk-premarket")
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            reports_dir = project_root / "reports" / "hk" / "premarket"
            captured: dict[str, object] = {}

            def runner(command, **_kwargs):
                captured["command"] = command
                reports_dir.mkdir(parents=True, exist_ok=True)
                (reports_dir / "report_20260731.md").write_text(
                    _foreign_report("HK09988", "HK00700").replace("美股", "港股"),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "", "")

            with patch.dict(os.environ, {"DSA_SCHEDULED_REPORT_CHANNEL": "qq"}):
                result = run_and_push(
                    profile,
                    project_root=project_root,
                    reports_dir=reports_dir,
                    timeout_seconds=60,
                    portfolio_loader=lambda: ["HK09988", "AAPL"],
                    watchlist_loader=lambda: ["hk00700", "HK09988", "600519"],
                    market_phase_loader=lambda _market: "premarket",
                    command_runner=runner,
                    pusher=lambda _content: {"success": True},
                )

        stocks_arg = captured["command"][captured["command"].index("--stocks") + 1]
        self.assertEqual(stocks_arg, "HK09988,HK00700")
        self.assertEqual(result["stock_count"], 2)
        self.assertEqual(result["portfolio_stock_count"], 1)
        self.assertEqual(result["watchlist_stock_count"], 2)

    def test_partial_aggregate_report_is_manifested_and_not_pushed(self):
        profile = parse_profile("us-intraday")
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            reports_dir = project_root / "reports" / "us" / "intraday"
            pushed: list[str] = []

            def runner(command, **_kwargs):
                reports_dir.mkdir(parents=True, exist_ok=True)
                (reports_dir / "report_20260731.md").write_text(
                    _foreign_report("AAPL"),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "", "")

            with self.assertRaisesRegex(RuntimeError, "aggregate report is incomplete"):
                run_and_push(
                    profile,
                    project_root=project_root,
                    reports_dir=reports_dir,
                    timeout_seconds=60,
                    portfolio_loader=lambda: ["AAPL", "MSFT"],
                    watchlist_loader=lambda: [],
                    market_phase_loader=lambda _market: "intraday",
                    command_runner=runner,
                    pusher=lambda content: pushed.append(content) or {"success": True},
                )

            manifest = reports_dir / "report_20260731.run.json"
            payload = json.loads(manifest.read_text(encoding="utf-8"))

        self.assertEqual(pushed, [])
        self.assertEqual(payload["coverage"]["status"], "partial")
        self.assertEqual(payload["coverage"]["missing_codes"], ["MSFT"])
        self.assertEqual(payload["delivery"]["status"], "not_attempted")

    def test_delivery_without_success_confirmation_fails_and_updates_manifest(self):
        profile = parse_profile("us-postmarket")
        with tempfile.TemporaryDirectory() as tmpdir:
            project_root = Path(tmpdir)
            reports_dir = project_root / "reports" / "us" / "postmarket"

            def runner(command, **_kwargs):
                reports_dir.mkdir(parents=True, exist_ok=True)
                (reports_dir / "report_20260731.md").write_text(
                    _foreign_report("AAPL"),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "", "")

            with self.assertRaisesRegex(RuntimeError, "did not confirm success"):
                run_and_push(
                    profile,
                    project_root=project_root,
                    reports_dir=reports_dir,
                    timeout_seconds=60,
                    portfolio_loader=lambda: ["AAPL"],
                    watchlist_loader=lambda: [],
                    market_phase_loader=lambda _market: "postmarket",
                    command_runner=runner,
                    pusher=lambda _content: {"success": False, "error": "secret detail"},
                )

            payload = json.loads(
                (reports_dir / "report_20260731.run.json").read_text(encoding="utf-8")
            )

        self.assertEqual(payload["coverage"]["status"], "complete")
        self.assertEqual(payload["delivery"]["status"], "failed")
        self.assertEqual(payload["delivery"]["failure_code"], "delivery_not_confirmed")
        self.assertNotIn("secret", json.dumps(payload))

    def test_report_directory_can_be_isolated_by_environment(self):
        with tempfile.TemporaryDirectory() as tmpdir, patch.dict(
            os.environ,
            {"REPORTS_DIR": tmpdir},
        ):
            service = NotificationService()
            path = Path(service.save_report_to_file("content"))
            saved_content = path.read_text(encoding="utf-8")

        self.assertEqual(path.parent, Path(tmpdir))
        self.assertEqual(saved_content, "content")

    def test_schedules_leave_room_for_peer_runs_and_keep_one_shared_lock(self):
        scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
        for profile, slot in {
            "hk-premarket": "07:00:00 Asia/Hong_Kong",
            "hk-intraday": "12:25:00 Asia/Hong_Kong",
            "hk-postmarket": "17:00:00 Asia/Hong_Kong",
            "us-premarket": "08:00:00 America/New_York",
            "us-intraday": "12:30:00 America/New_York",
            "us-postmarket": "16:15:00 America/New_York",
        }.items():
            timer = scripts_dir / f"daily-stock-analysis-qqbot-{profile}.timer"
            content = timer.read_text(encoding="utf-8")
            self.assertIn(f"OnCalendar=Mon..Fri *-*-* {slot}", content)
            self.assertIn(f"Unit=daily-stock-analysis-qqbot-market@{profile}.service", content)
        for name in ("active", "market@"):
            unit = scripts_dir / f"daily-stock-analysis-qqbot-{name}.service"
            content = unit.read_text(encoding="utf-8")
            self.assertIn("flock -w 1200 -E 75 /run/lock/daily-stock-analysis-qqbot-active.lock ", content)
            self.assertNotIn("Restart=", content)

    def test_hong_kong_break_and_new_york_dst_use_exchange_clock(self):
        for market, moment, phase in (
            ("hk", "2026-12-28T07:00:00+08:00", "premarket"),
            ("hk", "2026-12-28T12:25:00+08:00", "lunch_break"),
            ("hk", "2026-12-24T12:25:00+08:00", "postmarket"),
            ("us", "2026-07-06T20:00:00+08:00", "premarket"),
            ("us", "2026-12-28T21:00:00+08:00", "premarket"),
        ):
            with self.subTest(market=market, moment=moment):
                value = infer_market_phase(market, datetime.fromisoformat(moment))
                self.assertEqual(value.value, phase)

    def test_queued_intraday_after_early_close_skips_before_loading_holdings(self):
        forbidden = Mock(side_effect=AssertionError("expired phase cannot run"))
        with tempfile.TemporaryDirectory() as tmpdir:
            result = run_and_push(
                parse_profile("hk-intraday"), project_root=Path(tmpdir),
                reports_dir=Path(tmpdir), timeout_seconds=60, portfolio_loader=forbidden,
                watchlist_loader=forbidden, market_phase_loader=lambda _: "postmarket",
                command_runner=forbidden, pusher=forbidden,
            )
        self.assertEqual(result["reason"], "outside_profile_phase")
        forbidden.assert_not_called()

    def test_phase_change_while_analyzing_keeps_archive_without_delivery(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            report = root / "report_20260731.md"
            pusher = Mock(side_effect=AssertionError("expired report cannot be delivered"))

            def generate(command, **kwargs):
                report.write_text(_foreign_report(), encoding="utf-8")
                return subprocess.CompletedProcess(command, 0, "", "")

            result = run_and_push(
                parse_profile("us-premarket"), project_root=root, reports_dir=root,
                timeout_seconds=60, portfolio_loader=lambda: ["AAPL"], watchlist_loader=lambda: [],
                market_phase_loader=Mock(side_effect=["premarket", "intraday"]),
                command_runner=generate, pusher=pusher,
            )
            self.assertTrue(report.exists())
            manifest = json.loads(Path(result["run_manifest"]).read_text(encoding="utf-8"))
            self.assertEqual(manifest["delivery"], {"status": "skipped", "reason": "outside_profile_phase"})
            pusher.assert_not_called()

    def test_lunch_analysis_claim_precedes_delivery_and_second_run_skips(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            manifest = root / "report_20260731.run.json"
            delivered = []

            def generate(command, **kwargs):
                (root / "report_20260731.md").write_text(
                    _foreign_report("HK00700").replace("美股", "港股"), encoding="utf-8",
                )
                return subprocess.CompletedProcess(command, 0, "", "")

            def send(content):
                self.assertEqual(json.loads(manifest.read_text())["delivery"]["status"], "sending")
                delivered.append(content)
                return {"success": True}

            portfolio = Mock(return_value=["HK00700"])
            args = dict(
                project_root=root, reports_dir=root, timeout_seconds=60, portfolio_loader=portfolio,
                watchlist_loader=lambda: [], market_phase_loader=lambda _: "lunch_break",
                command_runner=generate, pusher=send,
            )
            first = run_and_push(parse_profile("hk-intraday"), **args)
            second = run_and_push(parse_profile("hk-intraday"), **args)
            self.assertTrue(first["success"])
            self.assertEqual(second["reason"], "already_delivered")
            portfolio.assert_called_once()
            self.assertEqual(len(delivered), 1)

    def test_us_session_date_controls_duplicate_and_ambiguous_receipt_checks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            manifest = root / "report_20261229.run.json"
            profile = parse_profile("us-postmarket")
            day = date(2026, 12, 28)
            created = datetime.fromisoformat("2026-12-29T05:45:00+08:00")
            for state in ("sending", "failed", "delivered", "not_attempted", "skipped"):
                manifest.write_text(json.dumps({
                    "profile": profile.name, "created_at": created.isoformat(),
                    "delivery": {"status": state},
                }))
                os.utime(manifest, (created.timestamp(), created.timestamp()))
                if state in {"sending", "failed"}:
                    with self.assertRaisesRegex(RuntimeError, "receipt verification"):
                        _already_delivered(root, profile, day)
                else:
                    self.assertEqual(_already_delivered(root, profile, day), state == "delivered")
                self.assertFalse(_already_delivered(root, profile, date(2026, 12, 29)))
                self.assertFalse(_already_delivered(root, parse_profile("us-intraday"), day))


if __name__ == "__main__":
    unittest.main()
