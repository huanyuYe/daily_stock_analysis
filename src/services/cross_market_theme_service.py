# -*- coding: utf-8 -*-
"""Evidence-first, twice-daily cross-market theme tracking reports."""

from __future__ import annotations

import json
import logging
import math
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence
from zoneinfo import ZoneInfo

from src.config import Config, get_config
from src.core.trading_calendar import (
    MarketPhase,
    build_market_phase_context,
    get_market_for_stock,
    resolve_historical_daily_bar_date,
)
from src.services.run_diagnostics import sanitize_diagnostic_text

logger = logging.getLogger(__name__)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_SUMMARY_LINE_RE = re.compile(
    r"\*\*(?P<name>.+?)\((?P<code>[^)]+)\)\*\*:\s*"
    r"(?P<action>[^|]+)\|\s*(?:评分|信心)\s*(?P<score>\d+)\s*\|\s*(?P<trend>.*)$"
)
_ALLOWED_PHASES = {"morning", "close"}


@dataclass(frozen=True)
class ThemeSpec:
    theme_id: str
    label: str
    keywords: tuple[str, ...]
    board_keywords: tuple[str, ...]
    us_proxies: tuple[str, ...]
    official_symbols: tuple[str, ...]
    target_symbols: tuple[str, ...]


def merge_watchlist(
    portfolio_codes: Iterable[str],
    configured_codes: Iterable[str],
) -> list[str]:
    """Return a stable, normalized union with portfolio entries first."""

    merged: list[str] = []
    for raw in [*portfolio_codes, *configured_codes]:
        code = str(raw or "").strip().upper()
        if code and code not in merged:
            merged.append(code)
    return merged


def load_theme_catalog(path: Path) -> list[ThemeSpec]:
    """Load and validate the auditable cross-market theme catalog."""

    payload = json.loads(path.read_text(encoding="utf-8"))
    if int(payload.get("version") or 0) != 1:
        raise ValueError("cross-market theme catalog version must be 1")
    raw_themes = payload.get("themes")
    if not isinstance(raw_themes, list) or not raw_themes:
        raise ValueError("cross-market theme catalog must contain themes")

    themes: list[ThemeSpec] = []
    seen: set[str] = set()
    for raw in raw_themes:
        if not isinstance(raw, Mapping):
            raise ValueError("each cross-market theme must be an object")
        theme_id = str(raw.get("id") or "").strip()
        label = str(raw.get("label") or "").strip()
        if not theme_id or not label or theme_id in seen:
            raise ValueError("cross-market theme ids and labels must be unique and non-empty")
        seen.add(theme_id)
        keywords = _string_tuple(raw.get("keywords"), preserve_case=True)
        board_keywords = _string_tuple(
            raw.get("board_keywords"), preserve_case=True
        ) or keywords
        proxies = _string_tuple(raw.get("us_proxies"))
        targets = _string_tuple(raw.get("target_symbols"))
        official = _string_tuple(raw.get("official_symbols"))
        if not keywords or not proxies or not targets:
            raise ValueError(f"cross-market theme {theme_id} requires keywords, proxies and targets")
        themes.append(
            ThemeSpec(
                theme_id=theme_id,
                label=label,
                keywords=keywords,
                board_keywords=board_keywords,
                us_proxies=proxies,
                official_symbols=official,
                target_symbols=targets,
            )
        )
    return themes


def parse_report_decisions(text: str) -> dict[str, dict[str, Any]]:
    """Extract only the rendered summary contract from an aggregate report."""

    result: dict[str, dict[str, Any]] = {}
    for line in (text or "").splitlines():
        match = _SUMMARY_LINE_RE.search(line)
        if match is None:
            continue
        code = match.group("code").strip().upper()
        result[code] = {
            "code": code,
            "name": match.group("name").strip(),
            "action": match.group("action").strip(),
            "score": int(match.group("score")),
            "trend": match.group("trend").strip(),
        }
    return result


def parse_market_review_rankings(text: str) -> dict[str, list[dict[str, Any]]]:
    """Parse rendered top/bottom industry and concept ranking tables."""

    result: dict[str, list[dict[str, Any]]] = {"leaders": [], "laggards": []}
    current: Optional[tuple[str, str]] = None
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        lowered = line.casefold()
        if line.startswith("#"):
            if "领涨" in line or "leading" in lowered:
                direction = "leaders"
            elif "领跌" in line or "lagging" in lowered:
                direction = "laggards"
            else:
                current = None
                continue
            category = (
                "concept"
                if "概念" in line or "concept" in lowered
                else "industry"
            )
            current = (direction, category)
            continue
        if current is None or not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if len(cells) < 3 or not cells[0].isdigit():
            continue
        change = _safe_float(cells[2].replace("%", "").replace("+", ""))
        if not cells[1] or change is None:
            continue
        direction, category = current
        result[direction].append(
            {
                "rank": int(cells[0]),
                "name": cells[1],
                "change_pct": change,
                "category": category,
            }
        )
    return result


class CrossMarketThemeService:
    """Build a US-catalyst morning report and an A/HK close validation report."""

    def __init__(
        self,
        *,
        project_root: Path,
        reports_root: Optional[Path] = None,
        output_root: Optional[Path] = None,
        config: Optional[Config] = None,
        catalog_path: Optional[Path] = None,
        quote_loader: Optional[Callable[[str], Any]] = None,
        intelligence_service: Any = None,
        regulatory_service: Any = None,
        now_provider: Optional[Callable[[], datetime]] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.project_root = Path(project_root)
        self.reports_root = Path(reports_root or self.project_root / "reports")
        self.output_root = Path(
            output_root or self.reports_root / "cross_market_theme"
        )
        self.config = config or get_config()
        configured_path = str(
            getattr(self.config, "cross_market_theme_config_path", "") or ""
        ).strip()
        selected_catalog = catalog_path or (
            Path(configured_path).expanduser() if configured_path else None
        )
        if selected_catalog is not None and not selected_catalog.is_absolute():
            selected_catalog = self.project_root / selected_catalog
        self.catalog_path = selected_catalog or (
            self.project_root / "config" / "cross_market_themes.json"
        )
        self.themes = load_theme_catalog(self.catalog_path)
        self._quote_loader = quote_loader
        self._intelligence_service = intelligence_service
        self._regulatory_service = regulatory_service
        self._now_provider = now_provider or (lambda: datetime.now(_SHANGHAI))
        self._sleep = sleep_fn

    def generate(self, phase: str, watchlist: Sequence[str]) -> dict[str, Any]:
        normalized_phase = str(phase or "").strip().lower()
        if normalized_phase not in _ALLOWED_PHASES:
            raise ValueError("phase must be morning or close")
        now = _as_shanghai(self._now_provider())
        normalized_watchlist = merge_watchlist([], watchlist)
        active_themes = [
            (theme, [code for code in theme.target_symbols if code in normalized_watchlist])
            for theme in self.themes
        ]
        active_themes = [(theme, targets) for theme, targets in active_themes if targets]
        if not active_themes:
            return self._skipped(normalized_phase, now, "no_catalog_targets_in_watchlist")
        if normalized_phase == "morning":
            return self._generate_morning(now, normalized_watchlist, active_themes)
        return self._generate_close(now, normalized_watchlist, active_themes)

    def _generate_morning(
        self,
        now: datetime,
        watchlist: list[str],
        active_themes: list[tuple[ThemeSpec, list[str]]],
    ) -> dict[str, Any]:
        us_context = build_market_phase_context(market="us", current_time=now)
        # A holiday can extend the weekend beyond 72 hours. An older US report
        # remains eligible only if it covers the most recent completed session.
        closed_days = (us_context.session_date - us_context.effective_daily_bar_date).days
        us_max_age = max(72.0 if now.weekday() == 0 else 18.0, 18.0 + 24 * closed_days)
        source_reports = {
            "us_postmarket": self._load_report("us", "postmarket", now, us_max_age),
            "us_market_review": self._load_report(
                "us", "postmarket", now, us_max_age, prefix="market_review"
            ),
            "cn_premarket": self._load_report("cn", "premarket", now, 4.0),
            "hk_premarket": self._load_report("hk", "premarket", now, 4.0),
        }
        if source_reports["us_postmarket"]["status"] != "available":
            return self._skipped(
                "morning",
                now,
                "fresh_us_postmarket_report_required",
                source_reports=source_reports,
            )

        decisions = self._merge_report_decisions(source_reports.values())
        news_window = max(
            float(getattr(self.config, "cross_market_theme_news_window_hours", 36)),
            72.0 if now.weekday() == 0 else 0.0,
        )
        news_items, news_status = self._load_news(now, news_window)

        proxy_codes = _stable_unique(
            code for theme, _targets in active_themes for code in theme.us_proxies
        )
        quotes = self._load_quotes(proxy_codes, now=now, max_age_hours=max(us_max_age, 30.0))

        official_codes = _stable_unique(
            [
                *(code for theme, _targets in active_themes for code in theme.official_symbols),
                *(
                    code
                    for _theme, targets in active_themes
                    for code in targets
                    if get_market_for_stock(code) == "hk"
                ),
            ]
        )
        official = self._load_official(official_codes, decisions, now, news_window)
        board_rankings = self._merge_board_rankings(source_reports.values())

        theme_rows: list[dict[str, Any]] = []
        for theme, targets in active_themes:
            proxy_rows = [quotes[code] for code in theme.us_proxies if code in quotes]
            metrics = _quote_metrics(proxy_rows, len(theme.us_proxies))
            direction = _morning_direction(metrics)
            matched_news = self._match_news(theme, news_items)
            requested_official = _stable_unique(
                [
                    *theme.official_symbols,
                    *(code for code in targets if get_market_for_stock(code) == "hk"),
                ]
            )
            official_checks = [official[code] for code in requested_official if code in official]
            board_evidence = _match_board_rankings(theme, board_rankings)
            evidence_complete = (
                metrics["coverage_ratio"] >= 2 / 3
                and bool(requested_official)
                and len(official_checks) == len(requested_official)
                and all(item["check_status"] in {"available", "empty"} for item in official_checks)
            )
            theme_rows.append(
                {
                    "id": theme.theme_id,
                    "label": theme.label,
                    "direction": direction,
                    "proxy_metrics": metrics,
                    "proxies": proxy_rows,
                    "targets": [
                        self._target_context(code, decisions, quote=None) for code in targets
                    ],
                    "news": matched_news,
                    "board_evidence": board_evidence,
                    "official_checks": official_checks,
                    "evidence_complete": evidence_complete,
                }
            )
        theme_rows.sort(
            key=lambda row: (
                row["proxy_metrics"]["average_change_pct"] is not None,
                row["proxy_metrics"]["average_change_pct"] or -math.inf,
            ),
            reverse=True,
        )
        snapshot = {
            "schema_version": 1,
            "phase": "morning",
            "as_of": now.isoformat(),
            "watchlist": watchlist,
            "catalog": str(self.catalog_path),
            "source_reports": _strip_report_text(source_reports),
            "news_status": news_status,
            "themes": theme_rows,
            "unmapped_watchlist": self._unmapped_watchlist(watchlist),
        }
        markdown = _render_morning(snapshot)
        return self._persist("morning", now, snapshot, markdown)

    def _generate_close(
        self,
        now: datetime,
        watchlist: list[str],
        active_themes: list[tuple[ThemeSpec, list[str]]],
    ) -> dict[str, Any]:
        morning_path = self._snapshot_path("morning", now)
        if not morning_path.is_file():
            return self._skipped("close", now, "same_day_morning_snapshot_required")
        try:
            morning = json.loads(morning_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Cross-market morning snapshot is unreadable: %s", exc)
            return self._skipped("close", now, "morning_snapshot_unreadable")
        morning_as_of = _parse_datetime(morning.get("as_of"))
        if morning_as_of is None or morning_as_of > now or _as_shanghai(morning_as_of).date() != now.date():
            return self._skipped("close", now, "same_day_morning_snapshot_required")

        source_reports = {
            "cn_postmarket": self._load_report("cn", "postmarket", now, 4.0),
            "hk_postmarket": self._load_report("hk", "postmarket", now, 4.0),
            "cn_market_review": self._load_report(
                "cn", "postmarket", now, 4.0, prefix="market_review"
            ),
            "hk_market_review": self._load_report(
                "hk", "postmarket", now, 4.0, prefix="market_review"
            ),
        }
        if not any(
            source_reports[key]["status"] == "available"
            for key in ("cn_postmarket", "hk_postmarket")
        ):
            return self._skipped(
                "close",
                now,
                "fresh_cn_or_hk_postmarket_report_required",
                source_reports=source_reports,
            )
        decisions = self._merge_report_decisions(source_reports.values())
        target_codes = _stable_unique(
            code for _theme, targets in active_themes for code in targets
        )
        quotes = self._load_quotes(target_codes, now=now, max_age_hours=8.0)
        news_window = float(
            getattr(self.config, "cross_market_theme_news_window_hours", 36)
        )
        news_items, news_status = self._load_news(now, min(news_window, 18.0))
        hk_codes = [code for code in target_codes if get_market_for_stock(code) == "hk"]
        official = self._load_official(hk_codes, decisions, now, min(news_window, 18.0))
        board_rankings = self._merge_board_rankings(source_reports.values())

        morning_by_id = {
            str(item.get("id")): item for item in morning.get("themes", []) if isinstance(item, Mapping)
        }
        theme_rows: list[dict[str, Any]] = []
        for theme, targets in active_themes:
            morning_theme = morning_by_id.get(theme.theme_id)
            if morning_theme is None:
                continue
            target_quotes = [quotes[code] for code in targets if code in quotes]
            metrics = _quote_metrics(target_quotes, len(targets))
            watchlist_validation = _close_validation(
                str(morning_theme.get("direction") or "unavailable"), metrics
            )
            board_evidence = _match_board_rankings(theme, board_rankings)
            board_alignment = _board_alignment(
                str(morning_theme.get("direction") or "unavailable"), board_evidence
            )
            validation = _combine_validation(watchlist_validation, board_alignment)
            matched_news = self._match_news(theme, news_items)
            official_checks = [official[code] for code in targets if code in official]
            theme_rows.append(
                {
                    "id": theme.theme_id,
                    "label": theme.label,
                    "morning_direction": morning_theme.get("direction"),
                    "morning_proxy_metrics": morning_theme.get("proxy_metrics", {}),
                    "validation": validation,
                    "watchlist_validation": watchlist_validation,
                    "validation_scope": (
                        "watchlist_and_board"
                        if board_evidence["leaders"] or board_evidence["laggards"]
                        else "watchlist_only"
                    ),
                    "board_alignment": board_alignment,
                    "board_evidence": board_evidence,
                    "target_metrics": metrics,
                    "targets": [
                        self._target_context(code, decisions, quote=quotes.get(code))
                        for code in targets
                    ],
                    "news": matched_news,
                    "official_checks": official_checks,
                }
            )
        snapshot = {
            "schema_version": 1,
            "phase": "close",
            "as_of": now.isoformat(),
            "morning_snapshot": str(morning_path),
            "morning_as_of": morning.get("as_of"),
            "watchlist": watchlist,
            "source_reports": _strip_report_text(source_reports),
            "news_status": news_status,
            "themes": theme_rows,
            "unmapped_watchlist": self._unmapped_watchlist(watchlist),
        }
        markdown = _render_close(snapshot)
        return self._persist("close", now, snapshot, markdown)

    def _load_report(
        self,
        market: str,
        phase: str,
        now: datetime,
        max_age_hours: float,
        *,
        prefix: str = "report",
    ) -> dict[str, Any]:
        directory = self.reports_root / market / phase
        candidates = sorted(
            directory.glob(f"{prefix}_*.md") if directory.is_dir() else [],
            key=lambda path: path.stat().st_mtime_ns,
            reverse=True,
        )
        if not candidates:
            return {"status": "missing", "market": market, "phase": phase}
        path = candidates[0]
        modified = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        age_hours = (now.astimezone(timezone.utc) - modified).total_seconds() / 3600
        valid = 0 <= age_hours <= max_age_hours
        if valid and phase == "postmarket":
            session = _completed_session(market, now)
            valid = session is not None and _completed_session(market, modified) == session
        result = {
            "status": "available" if valid else "stale",
            "market": market,
            "phase": phase,
            "kind": prefix,
            "path": str(path),
            "modified_at": modified.isoformat(),
            "age_hours": round(age_hours, 2),
            "max_age_hours": max_age_hours,
        }
        if result["status"] == "available":
            result["text"] = path.read_text(encoding="utf-8")
        return result

    def _merge_report_decisions(
        self,
        reports: Iterable[Mapping[str, Any]],
    ) -> dict[str, dict[str, Any]]:
        merged: dict[str, dict[str, Any]] = {}
        for report in reports:
            if report.get("status") == "available":
                merged.update(parse_report_decisions(str(report.get("text") or "")))
        return merged

    def _merge_board_rankings(
        self,
        reports: Iterable[Mapping[str, Any]],
    ) -> dict[str, list[dict[str, Any]]]:
        merged: dict[str, list[dict[str, Any]]] = {"leaders": [], "laggards": []}
        for report in reports:
            if report.get("status") != "available" or report.get("kind") != "market_review":
                continue
            parsed = parse_market_review_rankings(str(report.get("text") or ""))
            for direction in ("leaders", "laggards"):
                for item in parsed[direction]:
                    merged[direction].append(
                        {
                            **item,
                            "market": report.get("market"),
                            "source_report": report.get("path"),
                        }
                    )
        return merged

    def _load_quotes(
        self,
        codes: Sequence[str],
        *,
        now: datetime,
        max_age_hours: float,
    ) -> dict[str, dict[str, Any]]:
        from data_provider.base import DataFetchError, DataFetcherManager

        manager = DataFetcherManager() if self._quote_loader is None else None
        spacing = max(
            0.0,
            float(
                getattr(
                    self.config,
                    "cross_market_theme_proxy_request_interval_sec",
                    0.25,
                )
            ),
        )
        rows: dict[str, dict[str, Any]] = {}
        for index, code in enumerate(codes):
            market = get_market_for_stock(code)
            session = _completed_session(market, now)
            if session is None:
                rows[code] = {"code": code, "status": "unavailable", "reason": "no_completed_session"}
                continue
            if index and spacing:
                self._sleep(spacing)
            daily_error = None
            if manager is not None:
                try:
                    rows[code] = _daily_quote(manager, code, market, session)
                    continue
                except DataFetchError as exc:
                    # Provider messages may contain credential-bearing URLs.
                    daily_error = type(exc).__name__
                except _UnavailableClose as exc:
                    daily_error = str(exc)
            try:
                raw = (
                    manager.get_realtime_quote(code, log_final_failure=False)
                    if manager is not None else self._quote_loader(code)
                )
                rows[code] = _quote_to_dict(code, raw, now, max_age_hours)
            except Exception as exc:
                rows[code] = {
                    "code": code,
                    "status": "failed",
                    "error": sanitize_diagnostic_text(str(exc), max_length=180) or type(exc).__name__,
                }
            if daily_error:
                rows[code]["daily_error"] = daily_error
        return rows

    def _load_news(
        self,
        now: datetime,
        window_hours: float,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        service = self._intelligence_service
        if service is None:
            from src.services.intelligence_service import IntelligenceService

            service = IntelligenceService(config=self.config)
            self._intelligence_service = service
        refresh: dict[str, Any]
        try:
            refresh = dict(service.refresh_auto_sources(force=False))
        except Exception as exc:
            refresh = {
                "ok": False,
                "error": sanitize_diagnostic_text(str(exc), max_length=180) or type(exc).__name__,
            }
        collected: list[dict[str, Any]] = []
        errors: list[str] = []
        for market in ("us", "global", "cn", "hk"):
            try:
                page = service.list_items(market=market, page=1, page_size=100)
                collected.extend(page.get("items") or [])
            except Exception as exc:
                errors.append(
                    f"{market}:{sanitize_diagnostic_text(str(exc), max_length=120) or type(exc).__name__}"
                )
        cutoff = now.astimezone(timezone.utc) - timedelta(hours=max(1.0, window_hours))
        recent: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in collected:
            if not isinstance(item, Mapping):
                continue
            key = str(item.get("url") or item.get("id") or "")
            if not key or key in seen:
                continue
            observed_at = _parse_datetime(item.get("published_at")) or _parse_datetime(
                item.get("fetched_at")
            )
            if observed_at is not None and observed_at.astimezone(timezone.utc) < cutoff:
                continue
            seen.add(key)
            recent.append(
                {
                    "title": str(item.get("title") or "").strip(),
                    "summary": str(item.get("summary") or "").strip(),
                    "url": str(item.get("url") or "").strip(),
                    "source": str(item.get("source_name") or item.get("source") or "unknown").strip(),
                    "market": str(item.get("market") or "unknown").strip(),
                    "published_at": item.get("published_at"),
                    "fetched_at": item.get("fetched_at"),
                    "time_basis": "published_at" if item.get("published_at") else "fetched_at",
                }
            )
        recent.sort(
            key=lambda item: _parse_datetime(item.get("published_at") or item.get("fetched_at"))
            or datetime.min.replace(tzinfo=timezone.utc),
            reverse=True,
        )
        return recent, {
            "refresh": refresh,
            "query_errors": errors,
            "recent_item_count": len(recent),
            "window_hours": window_hours,
        }

    def _match_news(
        self,
        theme: ThemeSpec,
        news_items: Sequence[Mapping[str, Any]],
    ) -> list[dict[str, Any]]:
        max_items = max(
            1,
            int(getattr(self.config, "cross_market_theme_max_news_per_theme", 2)),
        )
        keywords = [keyword.casefold() for keyword in theme.keywords]
        matches: list[dict[str, Any]] = []
        for item in news_items:
            searchable = f"{item.get('title', '')} {item.get('summary', '')}".casefold()
            hit = [keyword for keyword in keywords if keyword in searchable]
            if not hit:
                continue
            row = dict(item)
            row["matched_keywords"] = hit[:4]
            matches.append(row)
            if len(matches) >= max_items:
                break
        return matches

    def _load_official(
        self,
        codes: Sequence[str],
        decisions: Mapping[str, Mapping[str, Any]],
        now: datetime,
        window_hours: float,
    ) -> dict[str, dict[str, Any]]:
        service = self._regulatory_service
        if service is None:
            from src.services.regulatory_disclosure_service import RegulatoryDisclosureService

            service = RegulatoryDisclosureService(config=self.config)
            self._regulatory_service = service
        cutoff = now.astimezone(timezone.utc) - timedelta(hours=max(1.0, window_hours))
        result: dict[str, dict[str, Any]] = {}
        for code in codes:
            name = str((decisions.get(code) or {}).get("name") or "")
            try:
                bundle = service.fetch(code, name, max_filings=6, lookback_days=14)
                payload = bundle.to_dict(include_items=True)
                recent_filings = []
                for filing in payload.get("filings") or []:
                    filed_at = _parse_datetime(filing.get("filed_at"))
                    if filed_at is None or filed_at.astimezone(timezone.utc) >= cutoff:
                        recent_filings.append(filing)
                raw_status = str(payload.get("status") or "unknown")
                if raw_status in {"available", "empty"}:
                    check_status = raw_status
                elif raw_status in {"unsupported", "disabled"}:
                    check_status = raw_status
                else:
                    check_status = "failed"
                result[code] = {
                    "code": code,
                    "name": name,
                    "check_status": check_status,
                    "bundle_status": raw_status,
                    "as_of": payload.get("as_of"),
                    "source_status": payload.get("source_status") or {},
                    "warnings": payload.get("warnings") or [],
                    "recent_filings": recent_filings[:3],
                }
            except Exception as exc:
                result[code] = {
                    "code": code,
                    "name": name,
                    "check_status": "failed",
                    "error": sanitize_diagnostic_text(str(exc), max_length=180) or type(exc).__name__,
                }
        return result

    def _target_context(
        self,
        code: str,
        decisions: Mapping[str, Mapping[str, Any]],
        *,
        quote: Optional[Mapping[str, Any]],
    ) -> dict[str, Any]:
        decision = dict(decisions.get(code) or {})
        result = {
            "code": code,
            "market": get_market_for_stock(code) or "unknown",
            "name": decision.get("name") or (quote or {}).get("name") or "",
            "report_action": decision.get("action"),
            "report_score": decision.get("score"),
            "report_trend": decision.get("trend"),
        }
        if quote is not None:
            result["quote"] = dict(quote)
        return result

    def _unmapped_watchlist(self, watchlist: Sequence[str]) -> list[str]:
        mapped = {code for theme in self.themes for code in theme.target_symbols}
        return [code for code in watchlist if code not in mapped]

    def _snapshot_path(self, phase: str, now: datetime) -> Path:
        return self.output_root / phase / f"theme_{now:%Y%m%d}.json"

    def _persist(
        self,
        phase: str,
        now: datetime,
        snapshot: dict[str, Any],
        markdown: str,
    ) -> dict[str, Any]:
        directory = self.output_root / phase
        directory.mkdir(parents=True, exist_ok=True)
        json_path = directory / f"theme_{now:%Y%m%d}.json"
        report_path = directory / f"theme_{now:%Y%m%d}.md"
        _atomic_write(json_path, json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n")
        _atomic_write(report_path, markdown.rstrip() + "\n")
        return {
            "success": True,
            "skipped": False,
            "phase": phase,
            "as_of": now.isoformat(),
            "report": str(report_path),
            "snapshot": str(json_path),
            "content": markdown,
            "theme_count": len(snapshot.get("themes") or []),
        }

    @staticmethod
    def _skipped(
        phase: str,
        now: datetime,
        reason: str,
        *,
        source_reports: Optional[Mapping[str, Mapping[str, Any]]] = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] = {
            "success": True,
            "skipped": True,
            "phase": phase,
            "as_of": now.isoformat(),
            "reason": reason,
        }
        if source_reports is not None:
            result["source_reports"] = _strip_report_text(source_reports)
        return result


def _render_morning(snapshot: Mapping[str, Any]) -> str:
    themes = list(snapshot.get("themes") or [])
    featured = _select_morning_themes(themes)
    strengthening = sum(item.get("direction") == "strengthening" for item in themes)
    weakening = sum(item.get("direction") == "weakening" for item in themes)
    unavailable = sum(item.get("direction") == "unavailable" for item in themes)
    lead_up = [item["label"] for item in featured if item.get("direction") == "strengthening"][:2]
    lead_down = [item["label"] for item in featured if item.get("direction") == "weakening"][:2]

    summary_parts = [f"隔夜主线中，{strengthening} 条强化、{weakening} 条走弱"]
    if lead_up:
        summary_parts.append("相对占优的是" + "、".join(lead_up))
    if lead_down:
        summary_parts.append("承压方向是" + "、".join(lead_down))
    if not lead_up and not lead_down:
        summary_parts.append("暂未形成一致的强弱方向")

    lines = [
        "# 主线观察 · 美股收盘映射",
        "",
        f"**{_display_time(snapshot.get('as_of'))} 盘前观点**",
        "",
        "**整体判断：**" + "，".join(summary_parts) + "。",
        "",
        "## 重点主线",
        "",
    ]
    if not featured:
        lines.extend(["当前可核验行情不足，今天不强行提炼产业主线。", ""])
    for index, theme in enumerate(featured, 1):
        metrics = theme.get("proxy_metrics") or {}
        lines.append(
            f"### {index}. {theme['label']}｜{_direction_label(theme.get('direction'))}"
        )
        lines.append("")
        lines.append(
            f"- **判断依据：**隔夜产业代理平均 {_pct(metrics.get('average_change_pct'))}，"
            f"上涨占比 {_ratio(metrics.get('positive_ratio'))}。"
        )
        if theme.get("news"):
            lines.append("- **催化线索：**" + _render_headline(theme["news"][0]))
        lines.append(
            "- **A/HK 观察：**" + _render_compact_targets(theme.get("targets") or [])
        )
        lines.append("")
    lines.extend(["## 今日观察", ""])
    lines.append(
        "下午重点看上述方向能否在 A/HK 形成板块扩散。若只涨少数映射标的，仍按局部分化处理。"
    )
    lines.extend(_coverage_note(themes, unavailable))
    lines.extend(["", "*主线观点不替代个股估值、仓位、止损和买卖决策。*"])
    return "\n".join(lines)


def _render_close(snapshot: Mapping[str, Any]) -> str:
    themes = list(snapshot.get("themes") or [])
    featured = _select_close_themes(themes)
    confirmed = sum(item.get("validation") == "confirmed" for item in themes)
    downside = sum(item.get("validation") == "confirmed_downside" for item in themes)
    falsified = sum(item.get("validation") == "falsified" for item in themes)
    mixed = sum(item.get("validation") == "mixed" for item in themes)
    unavailable = sum(item.get("validation") == "unavailable" for item in themes)

    lines = [
        "# 主线观察 · A/HK 收盘验证",
        "",
        f"**{_display_time(snapshot.get('as_of'))} 收盘观点**",
        "",
        f"**整体判断：**上午主线中，{confirmed} 条上行得到验证、{downside} 条下行得到验证、"
        f"{falsified} 条被市场证伪，{mixed} 条分化待观察。",
        "",
        "## 主线复盘",
        "",
    ]
    if not featured:
        lines.extend(["A/HK 收盘数据不足，暂不对上午主线作方向性验证。", ""])
    for index, theme in enumerate(featured, 1):
        metrics = theme.get("target_metrics") or {}
        lines.append(
            f"### {index}. {theme['label']}｜{_validation_label(theme.get('validation'))}"
        )
        lines.append("")
        lines.append(
            f"- **市场表现：**上午判断为{_direction_label(theme.get('morning_direction'))}，"
            f"A/HK 映射标的平均 {_pct(metrics.get('average_change_pct'))}，"
            f"上涨占比 {_ratio(metrics.get('positive_ratio'))}。"
        )
        lines.append(
            "- **标的反馈：**"
            + _render_compact_targets(theme.get("targets") or [], include_quote=True)
        )
        lines.append(
            "- **板块印证：**" + _render_compact_board_view(theme)
        )
        if theme.get("news"):
            lines.append("- **日内催化：**" + _render_headline(theme["news"][0]))
        lines.append("")
    lines.extend(["## 次日关注", ""])
    lines.append(
        "已验证方向观察能否延续，已证伪方向暂停追随。分化方向等待板块与多数标的重新同向。"
    )
    lines.extend(_coverage_note(themes, unavailable))
    lines.extend(["", "*主线验证不覆盖个股估值、仓位、止损和持仓约束。*"])
    return "\n".join(lines)


def _coverage_note(themes: Sequence[Mapping[str, Any]], unavailable: int) -> list[str]:
    notes = []
    if unavailable:
        notes.append(f"{unavailable} 条主线行情覆盖不足，未作方向性判断")
    if any(
        check.get("check_status") not in {"available", "empty"}
        for theme in themes
        for check in theme.get("official_checks") or []
    ):
        notes.append("部分官方披露未完成核验，相关方向仅作观察")
    return ["", "> 数据提示：" + "。".join(notes) + "。"] if notes else []


def _select_morning_themes(
    themes: Sequence[Mapping[str, Any]], *, limit: int = 4
) -> list[Mapping[str, Any]]:
    """Pick edited highlights while leaving the full evidence snapshot untouched."""

    def magnitude(item: Mapping[str, Any]) -> float:
        value = _safe_float((item.get("proxy_metrics") or {}).get("average_change_pct"))
        return abs(value) if value is not None else -1.0

    selected: list[Mapping[str, Any]] = []
    for direction in ("strengthening", "weakening"):
        bucket = [item for item in themes if item.get("direction") == direction]
        bucket.sort(key=magnitude, reverse=True)
        selected.extend(bucket[:2])
    remainder = [
        item
        for item in themes
        if item not in selected and item.get("direction") != "unavailable"
    ]
    remainder.sort(key=magnitude, reverse=True)
    selected.extend(remainder[: max(0, limit - len(selected))])
    return selected[:limit]


def _select_close_themes(
    themes: Sequence[Mapping[str, Any]], *, limit: int = 4
) -> list[Mapping[str, Any]]:
    priority = {
        "confirmed": 0,
        "confirmed_downside": 1,
        "falsified": 2,
        "mixed": 3,
    }

    def key(item: Mapping[str, Any]) -> tuple[int, float]:
        value = _safe_float((item.get("target_metrics") or {}).get("average_change_pct"))
        return (priority.get(str(item.get("validation")), 99), -(abs(value) if value is not None else -1.0))

    eligible = [item for item in themes if item.get("validation") != "unavailable"]
    return sorted(eligible, key=key)[:limit]


def _render_compact_targets(
    rows: Sequence[Mapping[str, Any]], *, include_quote: bool = False, limit: int = 5
) -> str:
    parts: list[str] = []
    for row in rows[:limit]:
        label = f"{row.get('name') or row.get('code')}({row.get('code')})"
        if include_quote:
            quote = row.get("quote") or {}
            label += " " + (
                _pct(quote.get("change_pct"))
                if quote.get("status") == "available"
                else "行情待补"
            )
        if row.get("report_action"):
            label += f"，{row.get('report_action')}"
        parts.append(label)
    if len(rows) > limit:
        parts.append(f"另 {len(rows) - limit} 只")
    return "；".join(parts) if parts else "暂无关注标的"


def _render_headline(item: Mapping[str, Any]) -> str:
    title = _escape_link_text(item.get("title") or "未命名资讯")
    url = str(item.get("url") or "").strip()
    source = str(item.get("source") or "").strip()
    headline = f"[{title}]({url})" if url else title
    return headline + (f"（{source}）" if source else "")


def _render_compact_board_view(theme: Mapping[str, Any]) -> str:
    evidence = theme.get("board_evidence") or {}
    rows = list(evidence.get("leaders") or []) + list(evidence.get("laggards") or [])
    if not rows:
        return "暂未进入行业/概念强弱榜，仅能确认关注标的层面的反馈。"
    names = "、".join(
        f"{item.get('name')} {_pct(item.get('change_pct'))}" for item in rows[:2]
    )
    return f"{names}，与上午方向{_board_alignment_label(theme.get('board_alignment'))}。"


def _display_time(value: Any) -> str:
    parsed = _parse_datetime(value)
    if parsed is None:
        return "时间待核验"
    return _as_shanghai(parsed).strftime("%Y年%m月%d日 %H:%M")


def _completed_session(market: Optional[str], now: datetime) -> Optional[date]:
    """Morning may span a US holiday. A/HK validation must cover today's close."""
    context = build_market_phase_context(market=market, current_time=now)
    if context.warnings:
        return None
    if context.phase == MarketPhase.POSTMARKET:
        return context.session_date
    if market == "us" and context.phase == MarketPhase.NON_TRADING:
        return context.effective_daily_bar_date
    return None


class _UnavailableClose(ValueError):
    """A safe, machine-readable reason to try a verified same-session snapshot."""


def _daily_quote(manager: Any, code: str, market: str, session: date) -> dict[str, Any]:
    """Use a single provider's consecutive, completed sessions for close-to-close returns."""
    previous = resolve_historical_daily_bar_date(market, session, "premarket")
    if previous is None:
        raise _UnavailableClose("previous_session_unavailable")
    data, provider = manager.get_daily_data(
        code,
        start_date=(previous - timedelta(days=10)).isoformat(),
        end_date=session.isoformat(),
        days=10,
    )
    if data is None or not {"date", "close"}.issubset(data.columns):
        raise _UnavailableClose("missing_daily_columns")
    quality = data.attrs.get("quality_status")
    if quality not in (None, "verified", "single_source"):
        raise _UnavailableClose("rejected_daily_quality")
    dates = data["date"].astype(str).str[:10]
    current = data[dates == session.isoformat()]
    prior = data[dates == previous.isoformat()]
    if len(current) != 1 or len(prior) != 1:
        raise _UnavailableClose("missing_or_duplicate_session")
    close = _safe_float(current.iloc[0]["close"])
    last = _safe_float(prior.iloc[0]["close"])
    if close is None or close <= 0 or last is None or last <= 0:
        raise _UnavailableClose("invalid_daily_close")
    change = _safe_float(current.iloc[0].get("pct_chg"))
    if change is None:
        change = (close / last - 1) * 100
    return {
        "code": code,
        "status": "available",
        "source": provider,
        "price": close,
        "change_pct": change,
        "session_date": session.isoformat(),
        "previous_session_date": previous.isoformat(),
        "trade_session": "regular_close",
        "provider_timestamp": None,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "timestamp_verified": False,
        "fresh_for_report_purpose": True,
        "freshness_basis": {"reference": "completed_daily_bar", "market": market},
        "data_quality": quality,
    }


def _quote_to_dict(
    code: str,
    raw: Any,
    now: datetime,
    max_age_hours: float,
) -> dict[str, Any]:
    if raw is None:
        return {"code": code, "status": "unavailable"}
    payload = raw.to_dict() if hasattr(raw, "to_dict") else dict(raw)
    change = _safe_float(payload.get("change_pct", payload.get("change_percent")))
    price = _safe_float(payload.get("price"))
    provider_at = _parse_datetime(payload.get("provider_timestamp"))
    timestamp_verified = False
    age_hours: Optional[float] = None
    if provider_at is not None:
        age_hours = (
            _as_shanghai(now).astimezone(timezone.utc) - provider_at.astimezone(timezone.utc)
        ).total_seconds() / 3600
        market = get_market_for_stock(code)
        session = _completed_session(market, now)
        observed = build_market_phase_context(market=market, current_time=provider_at)
        timestamp_verified = (
            0 <= age_hours <= max_age_hours
            and observed.phase == MarketPhase.POSTMARKET
            and observed.session_date == session
        )
    source = payload.get("source")
    source_value = getattr(source, "value", source) or "unknown"
    usable = (
        timestamp_verified and change is not None and price is not None and price > 0
        and payload.get("quality_status") in (None, "verified", "single_source")
        and not payload.get("is_expired")
    )
    return {
        "code": code,
        "name": str(payload.get("name") or "").strip(),
        "status": "available" if usable else "partial",
        "price": price,
        "change_pct": change,
        "source": str(source_value),
        "provider_timestamp": _serializable_time(payload.get("provider_timestamp")),
        "fetched_at": _serializable_time(payload.get("fetched_at")),
        "timestamp_verified": timestamp_verified,
        "fresh_for_report_purpose": timestamp_verified,
        "freshness_basis": {
            "reference": "provider_timestamp_vs_report_as_of",
            "max_age_hours": max_age_hours,
        },
        "provider_age_hours": round(age_hours, 2) if age_hours is not None else None,
        # Provider freshness uses the realtime adapter's generic TTL.  Keep it
        # as provenance, but do not use it as this completed-session report's
        # purpose-specific freshness verdict.
        "provider_is_stale": payload.get("is_stale"),
        "trade_session": payload.get("trade_session"),
        "data_quality": payload.get("data_quality"),
    }


def _quote_metrics(rows: Sequence[Mapping[str, Any]], expected_count: int) -> dict[str, Any]:
    values = [
        float(row["change_pct"])
        for row in rows
        if row.get("status") == "available"
        and row.get("fresh_for_report_purpose") is True
        and _safe_float(row.get("change_pct")) is not None
    ]
    available = len(values)
    expected = max(1, int(expected_count))
    return {
        "expected_count": expected_count,
        "available_count": available,
        "verified_timestamp_count": sum(
            1
            for row in rows
            if row.get("status") == "available" and row.get("timestamp_verified") is True
        ),
        "purpose_fresh_count": sum(
            1
            for row in rows
            if row.get("status") == "available"
            and row.get("fresh_for_report_purpose") is True
        ),
        "coverage_ratio": round(available / expected, 4),
        "average_change_pct": round(sum(values) / available, 4) if values else None,
        "positive_ratio": round(sum(value > 0 for value in values) / available, 4) if values else None,
        "negative_ratio": round(sum(value < 0 for value in values) / available, 4) if values else None,
    }


def _morning_direction(metrics: Mapping[str, Any]) -> str:
    if float(metrics.get("coverage_ratio") or 0) < 2 / 3:
        return "unavailable"
    average = _safe_float(metrics.get("average_change_pct"))
    positive = float(metrics.get("positive_ratio") or 0)
    negative = float(metrics.get("negative_ratio") or 0)
    if average is not None and average >= 1.0 and positive >= 2 / 3:
        return "strengthening"
    if average is not None and average <= -1.0 and negative >= 2 / 3:
        return "weakening"
    if average is not None and abs(average) < 0.5:
        return "flat"
    return "mixed"


def _close_validation(direction: str, metrics: Mapping[str, Any]) -> str:
    if direction == "unavailable" or float(metrics.get("coverage_ratio") or 0) < 0.6:
        return "unavailable"
    average = _safe_float(metrics.get("average_change_pct"))
    positive = float(metrics.get("positive_ratio") or 0)
    negative = float(metrics.get("negative_ratio") or 0)
    if average is None:
        return "unavailable"
    if direction == "strengthening":
        if average >= 0.5 and positive >= 0.6:
            return "confirmed"
        if average <= -0.5 and negative >= 0.6:
            return "falsified"
    elif direction == "weakening":
        if average <= -0.5 and negative >= 0.6:
            return "confirmed_downside"
        if average >= 0.5 and positive >= 0.6:
            return "falsified"
    return "mixed"


def _match_board_rankings(
    theme: ThemeSpec,
    rankings: Mapping[str, Sequence[Mapping[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    keywords = [keyword.casefold() for keyword in theme.board_keywords]
    result: dict[str, list[dict[str, Any]]] = {"leaders": [], "laggards": []}
    for direction in ("leaders", "laggards"):
        for item in rankings.get(direction) or []:
            name = str(item.get("name") or "").casefold()
            if not name or not any(keyword in name or name in keyword for keyword in keywords):
                continue
            result[direction].append(dict(item))
    return result


def _board_alignment(direction: str, evidence: Mapping[str, Any]) -> str:
    has_leader = bool(evidence.get("leaders"))
    has_laggard = bool(evidence.get("laggards"))
    if not has_leader and not has_laggard:
        return "unavailable"
    if has_leader and has_laggard:
        return "mixed"
    if direction == "strengthening":
        return "aligned" if has_leader else "contradictory"
    if direction == "weakening":
        return "aligned" if has_laggard else "contradictory"
    return "mixed"


def _combine_validation(watchlist_validation: str, board_alignment: str) -> str:
    if board_alignment == "unavailable":
        return watchlist_validation
    if board_alignment == "mixed":
        return "mixed" if watchlist_validation != "unavailable" else "unavailable"
    if board_alignment == "contradictory":
        if watchlist_validation in {"confirmed", "confirmed_downside"}:
            return "mixed"
        return watchlist_validation
    if board_alignment == "aligned" and watchlist_validation == "falsified":
        return "mixed"
    return watchlist_validation


def _strip_report_text(
    reports: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        name: {key: value for key, value in item.items() if key != "text"}
        for name, item in reports.items()
    }


def _string_tuple(value: Any, *, preserve_case: bool = False) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    items = []
    for raw in value:
        item = str(raw or "").strip()
        if not preserve_case:
            item = item.upper()
        if item and item not in items:
            items.append(item)
    return tuple(items)


def _stable_unique(values: Iterable[str]) -> list[str]:
    result: list[str] = []
    for raw in values:
        value = str(raw or "").strip().upper()
        if value and value not in result:
            result.append(value)
    return result


def _safe_float(value: Any) -> Optional[float]:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _parse_datetime(value: Any) -> Optional[datetime]:
    if isinstance(value, datetime):
        result = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            result = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if result.tzinfo is None:
        return result.replace(tzinfo=timezone.utc)
    return result


def _serializable_time(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    text = str(value).strip()
    return text or None


def _as_shanghai(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=_SHANGHAI)
    return value.astimezone(_SHANGHAI)


def _pct(value: Any) -> str:
    number = _safe_float(value)
    return "N/A" if number is None else f"{number:+.2f}%"


def _ratio(value: Any) -> str:
    number = _safe_float(value)
    return "N/A" if number is None else f"{number * 100:.0f}%"


def _direction_label(value: Any) -> str:
    return {
        "strengthening": "强化",
        "weakening": "走弱",
        "flat": "无明显方向",
        "mixed": "分化",
        "unavailable": "数据不足",
    }.get(str(value), "数据不足")


def _validation_label(value: Any) -> str:
    return {
        "confirmed": "已验证",
        "confirmed_downside": "下行已验证",
        "falsified": "已证伪",
        "mixed": "分化 / 待观察",
        "unavailable": "数据不足",
    }.get(str(value), "数据不足")


def _board_alignment_label(value: Any) -> str:
    return {
        "aligned": "同向",
        "contradictory": "反向",
        "mixed": "分化",
        "unavailable": "未命中榜单",
    }.get(str(value), "未命中榜单")


def _escape_link_text(value: str) -> str:
    return str(value).replace("[", "［").replace("]", "］")


def _atomic_write(path: Path, content: str) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)
