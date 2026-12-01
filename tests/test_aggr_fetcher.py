from types import SimpleNamespace
from unittest.mock import patch

import pytest

from data_provider.aggr_fetcher import AggrFetcher
from data_provider.base import DataFetchError, DataFetcherManager
from data_provider.realtime_types import RealtimeSource


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self.payload = payload
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        return self.responses.pop(0)


def config(**overrides):
    values = {
        "aggr_stock_base_url": "http://aggr.test",
        "aggr_stock_timeout_seconds": 3.0,
        "aggr_stock_refresh_on_read": False,
        "aggr_stock_legacy_fallback": True,
        "enable_realtime_quote": True,
        "realtime_cache_ttl": 600,
        "realtime_source_priority": "tencent",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def instrument_payload():
    return {
        "results": [{
            "id": 31,
            "canonical_symbol": "600089",
            "market_code": "CN",
            "name": "特变电工",
            "currency": "CNY",
            "active": 1,
        }]
    }


def snapshot_payload(*, quality="verified", expired=False):
    return {
        "schema_version": "stock-quote-snapshot-v1",
        "quality_status": quality,
        "as_of": "2026-08-28T07:30:51.001Z",
        "fused_at": "2026-08-30T10:22:14.944Z",
        "is_expired": expired,
        "missing_fields": ["pbRatio"],
        "fields": {
            "price": {
                "value": "19.3",
                "provenance": {
                    "provider": "tickflow",
                    "upstream_family": "tickflow",
                    "source_record_id": 91,
                },
            },
            "volume": {
                "value": "45420300",
                "provenance": {
                    "provider": "tickflow",
                    "upstream_family": "tickflow",
                    "source_record_id": 91,
                },
            },
        },
        "provider_results": [
            {"provider": "tickflow", "status": "success"},
            {"provider": "longbridge", "status": "failed", "error_code": "AUTH"},
        ],
    }


def test_aggr_quote_preserves_quality_provenance_and_failures():
    session = FakeSession([
        FakeResponse(instrument_payload()),
        FakeResponse(snapshot_payload()),
    ])
    with patch("src.config.get_config", return_value=config()):
        fetcher = AggrFetcher(session=session)
        quote = fetcher.get_realtime_quote("SH600089")

    assert quote.source is RealtimeSource.AGGR
    assert quote.price == 19.3
    assert quote.volume == 45420300
    assert quote.quality_status == "verified"
    assert quote.source_provenance["price"]["provider"] == "tickflow"
    assert quote.failed_sources == [{
        "provider": "longbridge", "status": "failed", "error_code": "AUTH"
    }]


@pytest.mark.parametrize("quality,expired", [
    ("conflict", False),
    ("stale", False),
    ("unavailable", False),
    ("unknown", False),
    ("verified", True),
])
def test_aggr_quote_fails_closed_on_unusable_snapshot(quality, expired):
    session = FakeSession([
        FakeResponse(instrument_payload()),
        FakeResponse(snapshot_payload(quality=quality, expired=expired)),
    ])
    with patch("src.config.get_config", return_value=config()):
        fetcher = AggrFetcher(session=session)
        with pytest.raises(DataFetchError, match="quote rejected"):
            fetcher.get_realtime_quote("600089")


def test_aggr_daily_bars_keep_one_provider_series_and_provenance():
    bars = {
        "schema_version": "stock-bar-series-v1",
        "quality_status": "verified",
        "provider": "tushare",
        "upstream_family": "tushare",
        "alternatives": [
            {"provider": "tushare", "row_count": 2},
            {"provider": "futu", "row_count": 1},
        ],
        "bars": [
            {
                "time": "2026-08-27T00:00:00.000Z", "session_date": "2026-08-27", "open": "18",
                "high": "19", "low": "17.8", "close": "18.8",
                "volume": "40000000", "amount": "760000000",
                "previous_close": "18.2", "source": {"source_record_id": 1},
            },
            {
                "time": "2026-08-28T04:00:00.000Z", "session_date": "2026-08-28", "open": "18.8",
                "high": "19.4", "low": "18.5", "close": "19.3",
                "volume": "45420276", "amount": "877243124",
                "previous_close": "18.8", "source": {"source_record_id": 2},
            },
        ]
    }
    session = FakeSession([FakeResponse(instrument_payload()), FakeResponse(bars)])
    with patch("src.config.get_config", return_value=config()):
        frame = AggrFetcher(session=session).get_daily_data(
            "600089", start_date="2026-08-01", end_date="2026-08-30", days=30
        )

    assert len(frame) == 2
    assert frame.iloc[-1]["date"].strftime("%Y-%m-%d") == "2026-08-28"
    assert frame.iloc[-1]["volume"] == 45420276
    assert frame.attrs["source"] == "aggr"
    assert frame.attrs["provider"] == "tushare"
    assert frame.attrs["source_record_ids"] == [1, 2]
    assert frame.attrs["bar_sources"] == [
        {"time": "2026-08-27T00:00:00.000Z", "session_date": "2026-08-27", "source_record_id": 1},
        {"time": "2026-08-28T04:00:00.000Z", "session_date": "2026-08-28", "source_record_id": 2},
    ]


@pytest.mark.parametrize("quality", ["conflict", "stale", "unavailable", "unknown"])
def test_aggr_daily_bars_fail_closed_on_unusable_series(quality):
    session = FakeSession([
        FakeResponse(instrument_payload()),
        FakeResponse({
            "schema_version": "stock-bar-series-v1",
            "quality_status": quality,
            "bars": [],
            "alternatives": [{"provider": "tushare"}, {"provider": "futu"}],
        }),
    ])
    with patch("src.config.get_config", return_value=config()):
        fetcher = AggrFetcher(session=session)
        with pytest.raises(DataFetchError, match="daily bars rejected"):
            fetcher.get_daily_data("600089", days=30)


def test_manager_prefers_aggr_quote_when_configured():
    session = FakeSession([
        FakeResponse(instrument_payload()),
        FakeResponse(snapshot_payload()),
    ])
    with patch("src.config.get_config", return_value=config()):
        aggr = AggrFetcher(session=session)
        manager = DataFetcherManager(fetchers=[aggr])
        quote = manager.get_realtime_quote("600089")

    assert quote is not None
    assert quote.source is RealtimeSource.AGGR


def quote_with_previous(previous, observation=11, provider="futu", change=None, price=110):
    payload = snapshot_payload(quality="single_source")
    source = {"provider": "futu", "observation_id": 11}
    fields = payload["fields"]
    fields["price"] = {"value": price, "provenance": source}
    fields["previousClose"] = {
        "value": previous, "provenance": {"provider": provider, "observation_id": observation},
    }
    if change is not None:
        fields["changePct"] = {"value": change, "provenance": source}
    session = FakeSession([FakeResponse(instrument_payload()), FakeResponse(payload)])
    with patch("src.config.get_config", return_value=config()):
        return AggrFetcher(session=session).get_realtime_quote("600089")


def test_missing_changes_reach_cross_market_metrics_with_provenance():
    from datetime import datetime, timezone
    from src.services.cross_market_theme_service import _quote_metrics, _quote_to_dict

    quote = quote_with_previous(100)
    assert quote.change_amount == 10
    assert quote.quality_status == "single_source"
    assert quote.source_provenance["change_pct"]["derived_from"] == ["price", "previousClose"]
    row = _quote_to_dict("600089", quote, datetime(2026, 8, 28, 8, tzinfo=timezone.utc), 2)
    metrics = _quote_metrics([row], 1)
    assert metrics["average_change_pct"] == 10
    assert metrics["verified_timestamp_count"] == 1


@pytest.mark.parametrize("previous,observation,provider", [
    (0, 11, "futu"), (None, 11, "futu"), ("inf", 11, "futu"),
    (100, 12, "futu"), (100, None, "futu"), (100, 11, "other"),
])
def test_no_derivation_from_invalid_or_mismatched_inputs(previous, observation, provider):
    quote = quote_with_previous(previous, observation, provider)
    assert quote.change_pct is None
    assert quote.change_amount is None


def test_keep_upstream_zero_and_provenance():
    quote = quote_with_previous(110, change=0)
    assert quote.change_pct == 0
    assert "derived_from" not in quote.source_provenance["change_pct"]


@pytest.mark.parametrize("price", [None, 0, -10, "inf"])
def test_invalid_primary_price_is_rejected(price):
    with pytest.raises(DataFetchError, match="usable price"):
        quote_with_previous(100, price=price)
