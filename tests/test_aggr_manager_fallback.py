from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from data_provider.base import DataFetchError, DataFetcherManager
from data_provider.realtime_types import RealtimeSource, UnifiedRealtimeQuote


@pytest.fixture(autouse=True)
def reset_daily_source_health():
    DataFetcherManager.reset_daily_source_health()
    yield
    DataFetcherManager.reset_daily_source_health()


@pytest.fixture
def config(monkeypatch):
    config = SimpleNamespace(
        aggr_stock_base_url="http://aggr.test",
        aggr_stock_legacy_fallback=False,
        enable_realtime_quote=True,
        realtime_source_priority="tickflow,tencent",
    )
    monkeypatch.setattr("src.config.get_config", lambda: config)
    return config


def make_fetcher(name, priority):
    return SimpleNamespace(
        name=name,
        priority=priority,
        is_available=Mock(return_value=True),
        get_daily_data=Mock(return_value=pd.DataFrame({"close": [10.0]})),
        get_realtime_quote=Mock(return_value=None),
    )


@pytest.mark.parametrize("stock_code", ["600519", "HK00700", "AAPL"])
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        ("empty", "empty result"),
        ("unavailable", "AggrFetcher 暂不可用"),
        ("circuit_open", "CircuitOpen"),
    ],
)
def test_strict_aggr_daily_route_excludes_legacy(config, stock_code, failure, reason):
    aggr = make_fetcher("AggrFetcher", -10)
    legacy = make_fetcher("YfinanceFetcher", 4)
    manager = DataFetcherManager(fetchers=[aggr, legacy])

    if failure == "empty":
        aggr.get_daily_data.return_value = pd.DataFrame()
    elif failure == "unavailable":
        aggr.is_available.return_value = False
    else:
        aggr.get_daily_data.side_effect = DataFetchError("Aggr unavailable")
        for _ in range(manager._daily_source_health.failure_threshold):
            with pytest.raises(DataFetchError, match="Aggr unavailable"):
                manager.get_daily_data(stock_code)
        aggr.get_daily_data.reset_mock()

    with pytest.raises(DataFetchError, match=reason):
        manager.get_daily_data(stock_code)

    legacy.get_daily_data.assert_not_called()
    if failure == "empty":
        aggr.get_daily_data.assert_called_once()
    else:
        aggr.get_daily_data.assert_not_called()


def test_strict_aggr_daily_route_rejects_missing_provider_when_aggr_is_configured(config):
    legacy = make_fetcher("YfinanceFetcher", 4)
    manager = DataFetcherManager(fetchers=[legacy])

    with pytest.raises(DataFetchError, match="AggrFetcher 暂不可用"):
        manager.get_daily_data("AAPL")

    legacy.get_daily_data.assert_not_called()


@pytest.mark.parametrize("stock_code", ["600519", "AAPL"])
def test_aggr_daily_route_can_still_fall_back_when_enabled(config, stock_code):
    config.aggr_stock_legacy_fallback = True
    aggr = make_fetcher("AggrFetcher", -10)
    aggr.get_daily_data.return_value = pd.DataFrame()
    legacy = make_fetcher("YfinanceFetcher", 4)
    manager = DataFetcherManager(fetchers=[aggr, legacy])

    _, source = manager.get_daily_data(stock_code)

    assert source == "YfinanceFetcher"
    aggr.get_daily_data.assert_called_once()
    legacy.get_daily_data.assert_called_once()


def test_us_index_retains_its_existing_fallback_route(config):
    aggr = make_fetcher("AggrFetcher", -10)
    yfinance = make_fetcher("YfinanceFetcher", 4)
    yfinance.get_daily_data.return_value = pd.DataFrame()
    finnhub = make_fetcher("FinnhubFetcher", 2)
    manager = DataFetcherManager(fetchers=[aggr, yfinance, finnhub])

    _, source = manager.get_daily_data("^GSPC")

    assert source == "FinnhubFetcher"
    yfinance.get_daily_data.assert_called_once()
    finnhub.get_daily_data.assert_called_once()
    aggr.get_daily_data.assert_not_called()


def test_strict_flag_without_aggr_configuration_preserves_legacy_route(config):
    config.aggr_stock_base_url = None
    legacy = make_fetcher("YfinanceFetcher", 4)
    manager = DataFetcherManager(fetchers=[legacy])

    _, source = manager.get_daily_data("AAPL")

    assert source == "YfinanceFetcher"
    legacy.get_daily_data.assert_called_once()


def test_strict_aggr_route_skips_legacy_daily_prefetch(config):
    aggr = make_fetcher("AggrFetcher", -10)
    tickflow = make_fetcher("TickFlowFetcher", 2)
    tickflow.prefetch_daily_klines = Mock(return_value=1)
    manager = DataFetcherManager(fetchers=[aggr, tickflow])

    assert manager.prefetch_daily_klines(["600519"]) == 0
    tickflow.prefetch_daily_klines.assert_not_called()


@pytest.mark.parametrize(
    ("stock_code", "legacy_name"),
    [("600519", "TickFlowFetcher"), ("HK00700", "AkshareFetcher"), ("AAPL", "YfinanceFetcher")],
)
@pytest.mark.parametrize("provider_registered", [True, False])
def test_strict_aggr_quote_excludes_legacy_when_unavailable(config, stock_code, legacy_name, provider_registered):
    aggr = make_fetcher("AggrFetcher", -10)
    aggr.is_available.return_value = False
    legacy = make_fetcher(legacy_name, 4)
    fetchers = [aggr, legacy] if provider_registered else [legacy]
    manager = DataFetcherManager(fetchers=fetchers)

    assert manager.get_realtime_quote(stock_code) is None

    aggr.get_realtime_quote.assert_not_called()
    legacy.get_realtime_quote.assert_not_called()


@pytest.mark.parametrize("stock_code", ["^GSPC", "7203.T", "005930.KS", "2330.TW"])
def test_strict_aggr_quote_retains_routes_for_excluded_symbols(config, stock_code):
    aggr = make_fetcher("AggrFetcher", -10)
    legacy = make_fetcher("YfinanceFetcher", 4)
    quote = UnifiedRealtimeQuote(code=stock_code, name="Stock", source=RealtimeSource.FALLBACK, price=1.0)
    legacy.get_realtime_quote.return_value = quote
    manager = DataFetcherManager(fetchers=[aggr, legacy])

    assert manager.get_realtime_quote(stock_code) is quote

    aggr.get_realtime_quote.assert_not_called()
    legacy.get_realtime_quote.assert_called_once_with(stock_code)


def test_strict_aggr_route_skips_legacy_quote_prefetch(config):
    aggr = make_fetcher("AggrFetcher", -10)
    tickflow = make_fetcher("TickFlowFetcher", 2)
    tickflow.prefetch_realtime_quotes = Mock(return_value=5)
    manager = DataFetcherManager(fetchers=[aggr, tickflow])

    assert manager.prefetch_realtime_quotes(["600519", "000001", "300750", "000858", "601318"]) == 0
    tickflow.prefetch_realtime_quotes.assert_not_called()
    aggr.get_realtime_quote.assert_not_called()
