# -*- coding: utf-8 -*-
"""Regression tests for YfinanceFetcher daily data normalization."""

from datetime import datetime
from unittest.mock import patch

import pandas as pd

from data_provider.yfinance_fetcher import YfinanceFetcher


def test_download_includes_requested_session_but_preserves_default_exclusive_today():
    candles = pd.DataFrame({
        "Open": [100, 101], "High": [102, 103], "Low": [99, 100],
        "Close": [101, 102], "Volume": [100, 120],
    }, index=pd.DatetimeIndex(["2026-12-30", "2026-12-31"], name="Date"))

    def download(*, start, end, **kwargs):
        return candles.loc[(candles.index >= start) & (candles.index < end)]

    with patch("data_provider.yfinance_fetcher.get_yahoo_request_gate"), \
            patch("yfinance.download", side_effect=download) as request, \
            patch("data_provider.base.datetime", wraps=datetime) as clock:
        clock.now.return_value = datetime(2026, 12, 31, 12)
        fetcher = YfinanceFetcher()
        explicit = fetcher.get_daily_data("AAPL", start_date="2026-12-31", end_date="2026-12-31")
        assert request.call_args.kwargs["start"] == "2026-12-31"
        assert request.call_args.kwargs["end"] == "2027-01-01"
        assert explicit.close.tolist() == [102]
        default = fetcher.get_daily_data("AAPL", days=2)
        assert request.call_args.kwargs["end"] == "2026-12-31"
        assert default.close.tolist() == [101]


def test_normalize_daily_data_recovers_unnamed_datetime_index_date_column() -> None:
    fetcher = YfinanceFetcher()
    raw = pd.DataFrame(
        {
            "Open": [10.0, 10.5],
            "High": [11.0, 11.2],
            "Low": [9.8, 10.1],
            "Close": [10.8, 11.0],
            "Volume": [1000, 1200],
        },
        index=pd.DatetimeIndex(["2026-05-25", "2026-05-26"]),
    )

    normalized = fetcher._normalize_data(raw, "DRAM")
    cleaned = fetcher._clean_data(normalized)

    assert "date" in normalized.columns
    assert cleaned["date"].dt.strftime("%Y-%m-%d").tolist() == ["2026-05-25", "2026-05-26"]
