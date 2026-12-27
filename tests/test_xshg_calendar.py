"""Check the 2027 SSE holiday notice and its consumers, including year-end windows."""

from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from data_provider.tencent_fetcher import TencentFetcher
from data_provider.tickflow_fetcher import TickFlowFetcher
from src.core import trading_calendar as trading


def test_2027_matches_all_sse_closure_ranges_without_opening_makeup_weekends():
    # The notice lists calendar-day ranges, while XSHG already excludes weekends.
    holiday_ranges = [
        ("01-01", "01-03"), ("02-05", "02-13"), ("04-03", "04-05"),
        ("05-01", "05-05"), ("06-09", "06-09"), ("09-15", "09-15"),
        ("10-01", "10-07"),
    ]
    expected = pd.bdate_range("2027-01-01", "2027-12-31")
    for start, end in holiday_ranges:
        expected = expected.difference(pd.date_range(f"2027-{start}", f"2027-{end}"))
    calendar = trading.get_exchange_calendar("XSHG")
    actual = calendar.sessions_in_range("2027-01-01", "2027-12-31")
    assert len(actual) == 243
    assert actual.date.tolist() == expected.date.tolist()


def test_extension_preserves_native_prior_schedule_and_year_boundary():
    native = trading.xcals.get_calendar("XSHG")
    calendar = trading.get_exchange_calendar("XSHG")
    # The frequency object embeds all future holidays, including the new year.
    pd.testing.assert_frame_equal(
        calendar.schedule.loc["2026"], native.schedule.loc["2026"], check_freq=False,
    )
    assert calendar.next_session("2026-12-31").date() == date(2027, 1, 4)
    assert not trading.is_market_open("cn", date(2027, 1, 1))
    assert trading.get_effective_trading_date("cn", datetime(2027, 1, 4, 10)) == date(2026, 12, 31)
    assert trading.get_effective_trading_date("cn", datetime(2027, 1, 4, 15)) == date(2027, 1, 4)
    assert trading.resolve_historical_daily_bar_date(
        "cn", date(2027, 2, 15), "premarket"
    ) == date(2027, 2, 4)
    assert trading.infer_market_phase("cn", datetime(2027, 2, 15, 12)) == trading.MarketPhase.LUNCH_BREAK


@pytest.mark.parametrize("code,symbol,start,first,accepted", [
    ("000001", "sz000001", "2027-02-05", "2027-02-15", True),
    ("HK00700", "hk00700", "2026-12-25", "2026-12-28", True),
    ("NVDA", "usNVDA.OQ", "2026-12-25", "2026-12-28", True),
    ("NVDA", "usNVDA.OQ", "2027-02-05", "2027-02-15", False),
])
def test_tencent_capped_history_respects_listing_market_holidays(code, symbol, start, first, accepted):
    rows = [
        [day.strftime("%Y-%m-%d"), "10", "10.5", "10.8", "9.9", "100", "200"]
        for day in pd.bdate_range(first, periods=800)
    ]
    with patch.object(TencentFetcher, "_resolve_us_exchange_symbol", return_value=symbol), \
            patch("data_provider.tencent_fetcher.requests.get") as request:
        request.return_value.json.return_value = {"data": {symbol: {"qfqday": rows}}}
        result = TencentFetcher()._fetch_raw_data(code, start, rows[-1][0])
    assert len(result) == (len(rows) if accepted else 0)


def test_tickflow_accepts_capped_daily_history_after_sse_closure():
    assert not TickFlowFetcher._is_daily_frame_truncated(
        dates=pd.Series(pd.to_datetime(["2027-10-08", "2027-10-11"])),
        start_date="2027-10-01", end_date="2027-10-11", count=2, returned_rows=2,
    )


def test_newer_upstream_calendar_is_preferred_and_other_exchanges_are_unchanged():
    native = SimpleNamespace(
        bound_max=lambda: pd.Timestamp("2028-12-31"), last_session=pd.Timestamp("2028-01-04"),
    )
    with patch.object(trading.xcals, "get_calendar", return_value=native):
        assert trading.get_exchange_calendar("XSHG") is native
    rolling = SimpleNamespace(
        bound_max=lambda: pd.Timestamp("2027-12-31"), last_session=pd.Timestamp("2027-12-24"),
    )
    with patch.object(trading.xcals, "get_calendar", side_effect=[rolling, native]) as retrieve:
        assert trading.get_exchange_calendar("XSHG") is native
        retrieve.assert_called_with("XSHG", end=pd.Timestamp("2027-12-31"))
    assert trading.get_exchange_calendar("XNYS") is trading.xcals.get_calendar("XNYS")
    with patch.object(trading, "_XCALS_AVAILABLE", False):
        assert trading.infer_market_phase("cn", datetime(2027, 1, 4, 10)) == trading.MarketPhase.UNKNOWN
        assert trading.first_trading_date_on_or_after("cn", date(2027, 1, 2)) == date(2027, 1, 4)
