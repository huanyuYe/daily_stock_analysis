# -*- coding: utf-8 -*-
"""Read-only Daily Stock Analysis adapter for aggr Service stock APIs."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta
from threading import RLock
from typing import Any, Dict, Optional

import pandas as pd
import requests

from .base import BaseFetcher, DataFetchError, STANDARD_COLUMNS, normalize_stock_code
from .realtime_types import (
    RealtimeSource, UnifiedRealtimeQuote, resolve_realtime_change_metrics, safe_float, safe_int,
)

logger = logging.getLogger(__name__)


class AggrFetcher(BaseFetcher):
    """Consume canonical stock snapshots and bars persisted by aggr Service."""

    name = "AggrFetcher"
    priority = -10

    _QUOTE_FIELD_MAP = {
        "price": "price",
        "changePct": "change_pct",
        "changeAmount": "change_amount",
        "volume": "volume",
        "amount": "amount",
        "volumeRatio": "volume_ratio",
        "turnoverRate": "turnover_rate",
        "amplitude": "amplitude",
        "open": "open_price",
        "high": "high",
        "low": "low",
        "previousClose": "pre_close",
        "peRatio": "pe_ratio",
        "pbRatio": "pb_ratio",
        "totalMarketValue": "total_mv",
        "circulatingMarketValue": "circ_mv",
        "change60d": "change_60d",
        "high52w": "high_52w",
        "low52w": "low_52w",
    }

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        timeout_seconds: Optional[float] = None,
        refresh_on_read: Optional[bool] = None,
        session: Optional[Any] = None,
    ) -> None:
        from src.config import get_config

        config = get_config()
        configured_url = base_url if base_url is not None else getattr(
            config, "aggr_stock_base_url", None
        )
        self.base_url = str(configured_url or "").strip().rstrip("/")
        configured_timeout = timeout_seconds if timeout_seconds is not None else getattr(
            config, "aggr_stock_timeout_seconds", 10.0
        )
        self.timeout_seconds = max(0.1, float(configured_timeout))
        self.refresh_on_read = bool(
            refresh_on_read
            if refresh_on_read is not None
            else getattr(config, "aggr_stock_refresh_on_read", False)
        )
        self.session = session or requests.Session()
        self._instrument_cache: Dict[str, Dict[str, Any]] = {}
        self._instrument_cache_lock = RLock()

    def is_available(self) -> bool:
        return bool(self.base_url)

    def _request_json(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        if not self.base_url:
            raise DataFetchError("[Aggr] AGGR_STOCK_BASE_URL is not configured")
        try:
            response = self.session.request(
                method,
                f"{self.base_url}{path}",
                timeout=self.timeout_seconds,
                **kwargs,
            )
            response.raise_for_status()
            payload = response.json()
        except Exception as exc:
            raise DataFetchError(f"[Aggr] {method} {path} failed: {exc}") from exc
        if not isinstance(payload, dict):
            raise DataFetchError(f"[Aggr] {method} {path} returned a non-object payload")
        return payload

    @staticmethod
    def _search_symbol(stock_code: str) -> str:
        normalized = normalize_stock_code(stock_code).upper()
        if normalized.startswith("HK") and normalized[2:].isdigit():
            return normalized[2:].zfill(5)
        return normalized

    def _resolve_instrument(self, stock_code: str) -> Dict[str, Any]:
        symbol = self._search_symbol(stock_code)
        with self._instrument_cache_lock:
            cached = self._instrument_cache.get(symbol)
        if cached is not None:
            return cached
        payload = self._request_json(
            "GET", "/v2/stocks/search", params={"q": symbol, "limit": 20}
        )
        rows = payload.get("results")
        if not isinstance(rows, list):
            raise DataFetchError("[Aggr] instrument search response has no results array")
        exact = [
            row for row in rows
            if str(row.get("canonical_symbol") or "").upper() == symbol
            and bool(row.get("active", True))
        ]
        if len(exact) != 1:
            raise DataFetchError(
                f"[Aggr] expected one active instrument for {stock_code}, found {len(exact)}"
            )
        with self._instrument_cache_lock:
            self._instrument_cache[symbol] = exact[0]
        return exact[0]

    def _fetch_raw_data(
        self, stock_code: str, start_date: str, end_date: str
    ) -> pd.DataFrame:
        instrument = self._resolve_instrument(stock_code)
        payload = self._request_json(
            "GET",
            f"/v3/stocks/{instrument['id']}/bars",
            params={
                "timeframe": "1d",
                "from": f"{start_date}T00:00:00Z",
                "to": f"{end_date}T23:59:59Z",
                "limit": 5000,
            },
        )
        rows = payload.get("bars")
        quality = str(payload.get("quality_status") or "unavailable")
        if quality not in {"verified", "single_source"}:
            raise DataFetchError(
                f"[Aggr] daily bars rejected for {stock_code}: quality={quality}"
            )
        if not isinstance(rows, list) or not rows:
            raise DataFetchError(f"[Aggr] no daily bars for {stock_code}")

        frame = pd.DataFrame(rows)
        upstream_family = payload.get("upstream_family")
        frame.attrs.update({
            "source": "aggr",
            "schema_version": payload.get("schema_version"),
            "quality_status": quality,
            "provider": payload.get("provider"),
            "upstream_families": [upstream_family] if upstream_family else [],
            "source_record_ids": sorted({
                int((row.get("source") or {})["source_record_id"])
                for row in rows
                if (row.get("source") or {}).get("source_record_id") is not None
            }),
            "bar_sources": [
                {
                    "time": row.get("time"),
                    "session_date": row.get("session_date"),
                    **dict(row.get("source") or {}),
                }
                for row in rows
            ],
            "verification": dict(payload.get("verification") or {}),
            "freshness": dict(payload.get("freshness") or {}),
            "alternatives": list(payload.get("alternatives") or []),
        })
        return frame

    def _normalize_data(self, df: pd.DataFrame, stock_code: str) -> pd.DataFrame:
        attrs = dict(df.attrs)
        normalized = df.rename(columns={"time": "date"}).copy()
        if "session_date" in normalized.columns:
            normalized["date"] = normalized["session_date"]
        if "previous_close" in normalized.columns:
            previous = pd.to_numeric(normalized["previous_close"], errors="coerce")
            close = pd.to_numeric(normalized["close"], errors="coerce")
            normalized["pct_chg"] = (close - previous) / previous * 100.0
        else:
            normalized["pct_chg"] = pd.to_numeric(
                normalized["close"], errors="coerce"
            ).pct_change() * 100.0
        normalized["code"] = normalize_stock_code(stock_code)
        keep = ["code"] + STANDARD_COLUMNS
        normalized = normalized[[column for column in keep if column in normalized.columns]]
        normalized.attrs.update(attrs)
        return normalized

    def get_daily_data(
        self,
        stock_code: str,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        days: int = 30,
    ) -> pd.DataFrame:
        end = end_date or datetime.now().strftime("%Y-%m-%d")
        start = start_date or (
            datetime.strptime(end, "%Y-%m-%d") - timedelta(days=max(1, days) * 2)
        ).strftime("%Y-%m-%d")
        result = super().get_daily_data(stock_code, start, end, days)
        return result.tail(max(1, days)).reset_index(drop=True)

    def get_realtime_quote(self, stock_code: str) -> Optional[UnifiedRealtimeQuote]:
        instrument = self._resolve_instrument(stock_code)
        instrument_id = instrument["id"]
        if self.refresh_on_read:
            self._request_json("POST", f"/v3/stocks/{instrument_id}/refresh", json={})
        snapshot = self._request_json("GET", f"/v3/stocks/{instrument_id}/snapshot")
        quality = str(snapshot.get("quality_status") or "unavailable")
        if quality not in {"verified", "single_source"} or snapshot.get("is_expired"):
            raise DataFetchError(
                f"[Aggr] quote rejected for {stock_code}: quality={quality}, "
                f"expired={bool(snapshot.get('is_expired'))}"
            )
        fields = snapshot.get("fields")
        if not isinstance(fields, dict) or "price" not in fields:
            raise DataFetchError(f"[Aggr] quote snapshot for {stock_code} has no price")

        values: Dict[str, Any] = {}
        provenance: Dict[str, Any] = {}
        for source_name, target_name in self._QUOTE_FIELD_MAP.items():
            field = fields.get(source_name)
            if not isinstance(field, dict):
                continue
            raw_value = field.get("value")
            values[target_name] = safe_int(raw_value) if target_name == "volume" else safe_float(raw_value)
            provenance[target_name] = field.get("provenance")

        price = values.get("price")
        if price is None or not math.isfinite(price) or price <= 0:
            raise DataFetchError(f"[Aggr] quote snapshot for {stock_code} has no usable price")
        previous = values.get("pre_close")
        price_source = provenance.get("price") or {}
        previous_source = provenance.get("pre_close") or {}
        if (
            previous is not None and math.isfinite(previous) and previous > 0
            and isinstance(price_source, dict) and isinstance(previous_source, dict)
            and price_source.get("provider")
            and price_source.get("provider") == previous_source.get("provider")
            and price_source.get("observation_id") is not None
            and price_source["observation_id"] == previous_source.get("observation_id")
        ):
            metrics = resolve_realtime_change_metrics(price=price, pre_close=previous)
            for key in ("change_pct", "change_amount"):
                if values.get(key) is None and math.isfinite(metrics[key]):
                    values[key] = metrics[key]
                    provenance[key] = {**price_source, "derived_from": ["price", "previousClose"]}

        provider_results = snapshot.get("provider_results")
        failed_sources = [
            result for result in provider_results or []
            if isinstance(result, dict) and result.get("status") == "failed"
        ]
        return UnifiedRealtimeQuote(
            code=normalize_stock_code(stock_code),
            name=str(instrument.get("name") or ""),
            source=RealtimeSource.AGGR,
            fetched_at=str(snapshot.get("fused_at") or "") or None,
            provider_timestamp=str(snapshot.get("as_of") or "") or None,
            is_stale=False,
            market=str(instrument.get("market_code") or "").lower() or None,
            currency=instrument.get("currency"),
            data_quality="ok" if quality == "verified" else "partial",
            missing_fields=list(snapshot.get("missing_fields") or []),
            schema_version=snapshot.get("schema_version"),
            quality_status=quality,
            source_provenance=provenance,
            provider_results=list(provider_results or []),
            failed_sources=failed_sources,
            **values,
        )
