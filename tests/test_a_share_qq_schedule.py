from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.run_a_share_and_push_qq import (
    archive_a_share_phase_reports,
    detect_a_share_report_phase,
    run_and_push,
)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("盘前", "premarket"),
        ("盘中", "intraday"),
        ("午间休市", "intraday"),
        ("临近收盘", "intraday"),
        ("盘后", "postmarket"),
    ],
)
def test_detect_a_share_report_phase(label: str, expected: str) -> None:
    assert detect_a_share_report_phase(f"市场状态：A股 · {label}") == expected


@pytest.mark.parametrize(
    ("script_name", "expected_option"),
    [
        ("run_a_share_and_push_qq.py", "--analysis-service"),
        ("qqbot_passive_report.py", "--reports-dir"),
    ],
)
def test_a_share_scripts_bootstrap_project_import_path(
    script_name: str,
    expected_option: str,
) -> None:
    script = Path(__file__).resolve().parents[1] / "scripts" / script_name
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
    assert expected_option in completed.stdout


def test_archive_a_share_phase_reports_preserves_report_and_fresh_review() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        reports_dir = Path(tmpdir)
        report = reports_dir / "report_20260812.md"
        review = reports_dir / "market_review_20260812.md"
        report.write_text("# report\n市场状态：A股 · 午间休市\n", encoding="utf-8")
        review.write_text("# review\n", encoding="utf-8")

        result = archive_a_share_phase_reports(reports_dir, report)

        assert result["phase"] == "intraday"
        assert (reports_dir / "cn/intraday/report_20260812.md").read_text(
            encoding="utf-8"
        ) == report.read_text(encoding="utf-8")
        assert (reports_dir / "cn/intraday/market_review_20260812.md").is_file()


def test_run_and_push_archives_fresh_report_before_delivery() -> None:
    with tempfile.TemporaryDirectory() as tmpdir:
        reports_dir = Path(tmpdir)
        pushed: list[str] = []

        def runner(command, **_kwargs):
            (reports_dir / "report_20260812.md").write_text(
                "\n".join(
                    [
                        "# 🎯 2026-08-12 决策仪表盘",
                        "市场状态：A股 · 盘后",
                        "## 📊 分析结果摘要",
                        "⚪ **测试(600000)**: 观望 | 评分 50 | 震荡",
                        "## ⚪ 测试 (600000)",
                    ]
                ),
                encoding="utf-8",
            )
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.dict(os.environ, {"DSA_SCHEDULED_REPORT_CHANNEL": "qq"}):
            result = run_and_push(
                reports_dir,
                analysis_service="daily-stock-analysis.service",
                timeout_seconds=60,
                command_runner=runner,
                pusher=lambda content: pushed.append(content) or {"success": True},
            )

        assert result["success"] is True
        assert result["archive"]["phase"] == "postmarket"
        assert Path(result["archive"]["report"]).is_file()
        assert result["within_target_duration"] is True
        assert len(pushed) == 1
        assert "600000" in pushed[0]
