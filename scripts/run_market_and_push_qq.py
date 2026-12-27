#!/usr/bin/env python3
"""Analyze Futu holdings plus configured watchlist symbols and push a fresh report."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.trading_calendar import get_market_now, infer_market_phase

try:
    from scripts.qqbot_active_report import TelegramStockDeliveryError, push_scheduled_stock_report
    from scripts.qqbot_passive_report import (
        DEFAULT_RETENTION_DAYS,
        extract_report_stock_codes,
        find_latest_report,
    )
except ModuleNotFoundError:
    from qqbot_active_report import TelegramStockDeliveryError, push_scheduled_stock_report
    from qqbot_passive_report import (
        DEFAULT_RETENTION_DAYS,
        extract_report_stock_codes,
        find_latest_report,
    )


@dataclass(frozen=True)
class MarketAnalysisProfile:
    market: str
    phase: str
    market_label: str
    phase_label: str

    @property
    def name(self) -> str:
        return f"{self.market}-{self.phase}"


_MARKET_LABELS = {"hk": "港股", "us": "美股"}
_PHASE_LABELS = {
    "premarket": "盘前",
    "intraday": "盘中",
    "postmarket": "盘后",
}
DEFAULT_TARGET_DURATION_SECONDS = 20 * 60


def _summarize_child_output(stdout: str, stderr: str) -> dict[str, int]:
    """Return non-sensitive counters from the captured analysis log."""

    combined = f"{stdout or ''}\n{stderr or ''}".lower()
    patterns = {
        "rate_limit": r"too many requests|rate.?limit|\b429\b",
        "timeout": r"timed out|请求超时|\btimeout\b",
        "earnings_options_failed": r"earnings/options fetch failed|earnings/options fetch timed out",
        "sec_failed": r"sec (?:ticker mapping|submissions|companyfacts) failed",
        "hkex_failed": r"hkexnews disclosure search failed",
        "search_failed": r"\[情报搜索\].*搜索失败",
    }
    return {name: len(re.findall(pattern, combined)) for name, pattern in patterns.items()}


def _build_report_coverage(
    expected_codes: Sequence[str],
    completed_codes: Sequence[str],
) -> dict[str, object]:
    """Build a deterministic completeness contract for one aggregate report."""

    expected = [str(code or "").strip().upper() for code in expected_codes if str(code or "").strip()]
    completed = [str(code or "").strip().upper() for code in completed_codes if str(code or "").strip()]
    expected_set = set(expected)
    completed_set = set(completed)
    duplicates = sorted(code for code, count in Counter(completed).items() if count > 1)
    missing = [code for code in expected if code not in completed_set]
    unexpected = [code for code in completed if code not in expected_set]
    complete = (
        not missing
        and not unexpected
        and not duplicates
        and len(completed) == len(expected)
    )
    return {
        "status": "complete" if complete else "partial",
        "expected_count": len(expected),
        "completed_count": len(completed),
        "expected_codes": expected,
        "completed_codes": completed,
        "missing_codes": missing,
        "unexpected_codes": unexpected,
        "duplicate_codes": duplicates,
    }


def _write_run_manifest(
    report_path: Path,
    *,
    profile: MarketAnalysisProfile,
    coverage: dict[str, object],
    upstream_diagnostics: dict[str, int],
    created_at: str,
    delivery_status: dict[str, object],
    parse_error: str | None = None,
) -> Path:
    """Persist a non-sensitive report/run contract next to the aggregate report."""

    manifest_path = report_path.with_name(f"{report_path.stem}.run.json")
    payload: dict[str, object] = {
        "schema_version": 1,
        "created_at": created_at,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "profile": profile.name,
        "report": report_path.name,
        "report_mtime_ns": report_path.stat().st_mtime_ns,
        "coverage": coverage,
        "upstream_diagnostics": upstream_diagnostics,
        "delivery": delivery_status,
    }
    if parse_error:
        payload["parse_error"] = parse_error[:300]
    temporary = manifest_path.with_name(f".{manifest_path.name}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    temporary.replace(manifest_path)
    return manifest_path


def parse_profile(value: str) -> MarketAnalysisProfile:
    """Parse the six explicitly supported HK/US scheduled-analysis profiles."""
    normalized = (value or "").strip().lower()
    market, separator, phase = normalized.partition("-")
    if (
        not separator
        or market not in _MARKET_LABELS
        or phase not in _PHASE_LABELS
    ):
        raise ValueError(
            "profile must be one of hk-premarket, hk-intraday, hk-postmarket, "
            "us-premarket, us-intraday, us-postmarket"
        )
    return MarketAnalysisProfile(
        market=market,
        phase=phase,
        market_label=_MARKET_LABELS[market],
        phase_label=_PHASE_LABELS[phase],
    )


def filter_market_stock_codes(
    stock_codes: Sequence[str],
    market: str,
) -> list[str]:
    """Keep only target-market symbols while preserving portfolio order."""
    from src.core.trading_calendar import get_market_for_stock

    result: list[str] = []
    for raw_code in stock_codes:
        code = str(raw_code or "").strip().upper()
        if code and get_market_for_stock(code) == market and code not in result:
            result.append(code)
    return result


def _default_reports_dir(
    project_root: Path,
    profile: MarketAnalysisProfile,
) -> Path:
    configured = (os.getenv("REPORTS_DIR") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else project_root / path
    return project_root / "reports" / profile.market / profile.phase


def _analysis_environment(
    reports_dir: Path,
    profile: MarketAnalysisProfile,
) -> dict[str, str]:
    env = dict(os.environ)
    env.update(
        {
            "REPORTS_DIR": str(reports_dir),
            "RUN_IMMEDIATELY": "true",
            "SCHEDULE_ENABLED": "false",
            "MARKET_REVIEW_ENABLED": "true",
            "MARKET_REVIEW_REGION": profile.market,
        }
    )
    return env


def _phase_skip_reason(profile: MarketAnalysisProfile, phase: object) -> str | None:
    actual = str(getattr(phase, "value", phase) or "").strip().lower()
    if actual == "non_trading":
        return "non_trading_day"
    if actual in {"lunch_break", "closing_auction"}:
        actual = "intraday"
    if actual not in _PHASE_LABELS:
        return "market_calendar_unavailable"
    return None if actual == profile.phase else "outside_profile_phase"


def _already_delivered(
    reports_dir: Path, profile: MarketAnalysisProfile, session_date: date
) -> bool:
    """Check receipts under the systemd lock, using exchange dates, not host filenames."""
    for path in reports_dir.glob("report_*.run.json"):
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        if get_market_now(profile.market, modified).date() != session_date:
            continue
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("profile") != profile.name:
            continue
        created = datetime.fromisoformat(manifest["created_at"])
        if get_market_now(profile.market, created).date() != session_date:
            continue
        status = manifest["delivery"]["status"]
        if status == "delivered":
            return True
        if status in {"sending", "failed"}:
            raise RuntimeError(
                f"{profile.name} prior delivery requires receipt verification before retry: {path}"
            )
    return False


def run_and_push(
    profile: MarketAnalysisProfile,
    *,
    project_root: Path,
    reports_dir: Path,
    timeout_seconds: int,
    target_duration_seconds: int = DEFAULT_TARGET_DURATION_SECONDS,
    portfolio_loader: Callable[[], list[str]] | None = None,
    watchlist_loader: Callable[[], list[str]] | None = None,
    market_phase_loader: Callable[[str], object] | None = None,
    command_runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
    pusher: Callable[[str], dict[str, object]] | None = None,
) -> dict[str, object]:
    """Load holdings/watchlist read-only, analyze one phase, and push fresh output."""
    run_started = time.monotonic()
    if market_phase_loader is None:
        market_phase_loader = infer_market_phase

    session_date = get_market_now(profile.market).date()
    skip_reason = _phase_skip_reason(profile, market_phase_loader(profile.market))
    if not skip_reason and _already_delivered(reports_dir, profile, session_date):
        skip_reason = "already_delivered"
    if skip_reason:
        return {
            "success": True,
            "skipped": True,
            "profile": profile.name,
            "reason": skip_reason,
        }

    if portfolio_loader is None:
        from src.brokers.futu.portfolio import load_futu_stock_codes

        portfolio_loader = load_futu_stock_codes
    if watchlist_loader is None:
        from src.config import get_config

        watchlist_loader = lambda: list(get_config().stock_list)

    portfolio_codes = portfolio_loader()
    watchlist_codes = watchlist_loader()
    portfolio_market_codes = filter_market_stock_codes(portfolio_codes, profile.market)
    watchlist_market_codes = filter_market_stock_codes(watchlist_codes, profile.market)
    stock_codes = list(portfolio_market_codes)
    stock_codes.extend(code for code in watchlist_market_codes if code not in stock_codes)
    if not stock_codes:
        return {
            "success": True,
            "skipped": True,
            "profile": profile.name,
            "reason": "no_target_market_holdings_or_watchlist",
        }

    reports_dir.mkdir(parents=True, exist_ok=True)
    previous = find_latest_report(
        reports_dir,
        retention_days=DEFAULT_RETENTION_DAYS,
    )
    previous_mtime = previous.stat().st_mtime_ns if previous else 0
    command = [
        sys.executable,
        str(project_root / "main.py"),
        "--stocks",
        ",".join(stock_codes),
        "--analysis-phase",
        profile.phase,
        "--no-notify",
    ]
    completed = command_runner(
        command,
        cwd=project_root,
        env=_analysis_environment(reports_dir, profile),
        check=False,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
    )
    analysis_duration_seconds = time.monotonic() - run_started
    upstream_diagnostics = _summarize_child_output(
        completed.stdout or "",
        completed.stderr or "",
    )
    if completed.returncode != 0:
        error = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(
            f"{profile.name} analysis failed with code {completed.returncode}: "
            f"{error[-1000:]}"
        )

    latest = find_latest_report(
        reports_dir,
        retention_days=DEFAULT_RETENTION_DAYS,
    )
    if latest is None:
        raise RuntimeError(
            f"{profile.name} analysis completed without an aggregate report"
        )
    latest_mtime = latest.stat().st_mtime_ns
    # ``previous_mtime`` is the authoritative freshness guard.  Comparing the
    # report mtime with a nanosecond wall-clock sample as well is unreliable on
    # filesystems whose timestamp resolution is coarser than ``time.time_ns``
    # (observed on the Linux deployment host), and can reject a report that the
    # child process has just created.  If no retained report existed before the
    # child ran, ``find_latest_report`` returning a file afterwards is already
    # sufficient evidence that it is new.
    if latest_mtime <= previous_mtime:
        raise RuntimeError(
            f"{profile.name} analysis did not create or update an aggregate report; "
            "refusing to push stale content"
        )

    parse_error: str | None = None
    try:
        completed_codes = extract_report_stock_codes(latest)
    except (OSError, ValueError) as exc:
        completed_codes = []
        parse_error = f"{type(exc).__name__}: {exc}"
    coverage = _build_report_coverage(stock_codes, completed_codes)
    manifest_created_at = datetime.now(timezone.utc).isoformat()
    incomplete = bool(parse_error or coverage["status"] != "complete")
    # A long analysis can finish after the open, early close, or trading date.
    # Keep the archive but never send an expired phase as a current signal.
    skip_reason = _phase_skip_reason(profile, market_phase_loader(profile.market))
    if get_market_now(profile.market).date() != session_date:
        skip_reason = "session_changed"
    # Persist the in-flight claim before the first network write. A crash after
    # acceptance but before the final receipt must not trigger a duplicate.
    delivery_status = {"status": "sending"}
    if incomplete:
        delivery_status = {"status": "not_attempted"}
    elif skip_reason:
        delivery_status = {"status": "skipped", "reason": skip_reason}
    manifest_path = _write_run_manifest(
        latest,
        profile=profile,
        coverage=coverage,
        upstream_diagnostics=upstream_diagnostics,
        created_at=manifest_created_at,
        delivery_status=delivery_status,
        parse_error=parse_error,
    )
    if incomplete:
        raise RuntimeError(
            f"{profile.name} aggregate report is incomplete: "
            f"expected={coverage['expected_count']} completed={coverage['completed_count']} "
            f"missing={coverage['missing_codes']} unexpected={coverage['unexpected_codes']}; "
            f"manifest={manifest_path}"
        )
    if skip_reason:
        return {
            "success": True, "skipped": True, "reason": skip_reason,
            "profile": profile.name, "report": str(latest), "run_manifest": str(manifest_path),
        }

    report_label = f"{profile.market_label} · {profile.phase_label}"
    history_dir = reports_dir
    if reports_dir.name == profile.phase and reports_dir.parent.name == profile.market:
        history_dir = reports_dir.parent.parent
    try:
        delivery = push_scheduled_stock_report(
            latest,
            market=profile.market,
            history_dir=history_dir,
            report_label=report_label,
            qq_heading=f"# {report_label}分析\n\n",
            pusher=pusher,
        )
    except Exception as exc:
        failure = {
            "status": "failed",
            "failure_code": "delivery_exception",
            "error_type": type(exc).__name__,
        }
        if isinstance(exc, TelegramStockDeliveryError):
            failure.update(channel="telegram", message_ids=exc.message_ids)
        _write_run_manifest(
            latest,
            profile=profile,
            coverage=coverage,
            upstream_diagnostics=upstream_diagnostics,
            created_at=manifest_created_at,
            delivery_status=failure,
        )
        raise
    disabled = (
        isinstance(delivery, dict) and delivery.get("channel") == "disabled"
        and delivery.get("status") == "skipped" and delivery.get("reason") == "delivery_disabled"
    )
    if not disabled and (not isinstance(delivery, dict) or delivery.get("success") is not True):
        _write_run_manifest(
            latest,
            profile=profile,
            coverage=coverage,
            upstream_diagnostics=upstream_diagnostics,
            created_at=manifest_created_at,
            delivery_status={
                "status": "failed",
                "failure_code": "delivery_not_confirmed",
            },
        )
        raise RuntimeError(f"{profile.name} delivery did not confirm success")

    delivery_status: dict[str, object] = {"status": "skipped" if disabled else "delivered"}
    if disabled:
        delivery_status["reason"] = "delivery_disabled"
    if delivery.get("channel") in ("disabled", "telegram"):
        delivery_status["channel"] = delivery["channel"]
    if delivery.get("channel") == "telegram":
        delivery_status["message_ids"] = delivery["message_ids"]
        delivery_status["method"] = delivery.get("method")
    for key in ("parts", "characters", "document_bytes", "summary_count", "detail_count"):
        value = delivery.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            delivery_status[key] = value
    _write_run_manifest(
        latest,
        profile=profile,
        coverage=coverage,
        upstream_diagnostics=upstream_diagnostics,
        created_at=manifest_created_at,
        delivery_status=delivery_status,
    )
    total_duration_seconds = time.monotonic() - run_started
    target_seconds = max(1, int(target_duration_seconds))
    return {
        "success": True,
        "skipped": False,
        "profile": profile.name,
        "stock_count": len(stock_codes),
        "portfolio_stock_count": len(portfolio_market_codes),
        "watchlist_stock_count": len(watchlist_market_codes),
        "report": str(latest),
        "report_mtime_ns": latest_mtime,
        "run_manifest": str(manifest_path),
        "report_coverage": coverage,
        "delivery": delivery,
        "analysis_duration_seconds": round(analysis_duration_seconds, 3),
        "total_duration_seconds": round(total_duration_seconds, 3),
        "target_duration_seconds": target_seconds,
        "within_target_duration": total_duration_seconds <= target_seconds,
        "upstream_diagnostics": upstream_diagnostics,
    }


def parse_args() -> argparse.Namespace:
    project_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--profile",
        required=True,
        help="hk/us market and premarket/intraday/postmarket phase",
    )
    parser.add_argument("--project-root", type=Path, default=project_root)
    parser.add_argument("--reports-dir", type=Path)
    parser.add_argument("--timeout", type=int, default=4 * 60 * 60)
    parser.add_argument(
        "--target-duration",
        type=int,
        default=DEFAULT_TARGET_DURATION_SECONDS,
        help="report delivery SLO in seconds; records compliance without dropping data",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        profile = parse_profile(args.profile)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    project_root = args.project_root.resolve()
    reports_dir = (
        args.reports_dir.expanduser().resolve()
        if args.reports_dir is not None
        else _default_reports_dir(project_root, profile)
    )
    result = run_and_push(
        profile,
        project_root=project_root,
        reports_dir=reports_dir,
        timeout_seconds=args.timeout,
        target_duration_seconds=args.target_duration,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
