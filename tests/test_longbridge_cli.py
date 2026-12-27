"""Exercise Longbridge daily routing offline, replacing only the CLI process."""

import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pandas as pd
import pytest

from data_provider.base import DataFetchError, DataFetcherManager
from data_provider.longbridge_cli import LongbridgeDailyCLI
from data_provider.longbridge_fetcher import LongbridgeFetcher


@pytest.fixture
def process(monkeypatch, tmp_path):
    binary = tmp_path / "longbridge cli"
    binary.touch(mode=0o700)
    monkeypatch.setenv("DSA_LONGBRIDGE_CLI", str(binary))
    for key in ("DSA_LONGBRIDGE_CLI_USER", "LONGBRIDGE_APP_KEY", "LONGBRIDGE_APP_SECRET",
                "LONGBRIDGE_ACCESS_TOKEN", "LONGBRIDGE_OAUTH_CLIENT_ID", "LONGBRIDGE_PRIORITY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(os, "geteuid", lambda: 2001, raising=False)
    monkeypatch.setattr("src.config.get_config", lambda: SimpleNamespace(aggr_stock_legacy_fallback=True))
    run = Mock(return_value=SimpleNamespace(stdout=b"[]"))
    monkeypatch.setattr("data_provider.longbridge_cli.subprocess.run", run)
    return run


def _bar(time, close="101"):
    return {"time": time, "open": "100", "close": close, "high": "102", "low": "99",
            "volume": "2000", "turnover": "202000.5"}


@pytest.mark.parametrize("code,symbol", [
    ("HK00700", "700.HK"), ("hk700", "700.HK"), ("0700.HK", "700.HK"),
    ("0941", "941.HK"), ("09988", "9988.HK"), ("aapl.US", "AAPL.US"),
    ("BRK.B", "BRK.B.US"), ("510300", "510300.SH"), ("159915", "159915.SZ"),
])
def test_symbol_preserves_market_and_share_class(code, symbol):
    assert LongbridgeDailyCLI.symbol(code)[0] == symbol


@pytest.mark.parametrize("code,start,end", [
    ("--help", "2026-01-01", "2026-01-02"),
    ("920748", "2026-01-01", "2026-01-02"),
    ("AAPL", "2026-01-01", "--help"),
    ("AAPL", "20260101", "2026-01-02"),
    ("AAPL", "2026-02-29", "2026-03-01"),
    ("AAPL", "2026-01-03", "2026-01-02"),
])
def test_invalid_inputs_never_spawn_a_process(process, code, start, end):
    with pytest.raises(ValueError):
        LongbridgeDailyCLI().research_bars(code, start, end, adjusted=True)
    process.assert_not_called()


def test_static_lookup_batches_only_requested_symbols_and_drops_privileges(process, monkeypatch, tmp_path):
    pwd = pytest.importorskip("pwd")
    home = str(tmp_path / "account")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=2001, pw_gid=2002, pw_dir=home))
    monkeypatch.setenv("DSA_LONGBRIDGE_CLI_USER", "fixture")
    monkeypatch.setenv("LONGBRIDGE_ACCESS_TOKEN", "sensitive-value")
    process.return_value.stdout = json.dumps([
        {"symbol": "700.HK", "name": "腾讯控股"}, {"symbol": "AAPL.US", "name": "Apple"},
        {"symbol": "TSLA.US", "name": "unrequested"},
    ]).encode()
    assert LongbridgeDailyCLI().names(["HK00700", "AAPL"]) == {"HK00700": "腾讯控股", "AAPL": "Apple"}
    process.assert_called_once_with(
        [os.environ["DSA_LONGBRIDGE_CLI"], "static", "700.HK", "AAPL.US", "--format", "json"],
        timeout=20, stdin=subprocess.DEVNULL, capture_output=True, check=True, cwd=home,
        env={"HOME": home, "PATH": os.defpath, "LANG": "zh_CN.UTF-8"},
        user=2001, group=2002, extra_groups=[],
    )


def test_root_and_invalid_executables_are_rejected_before_launch(process, monkeypatch, tmp_path):
    pwd = pytest.importorskip("pwd")
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(PermissionError):
        LongbridgeDailyCLI().names(["AAPL"])
    monkeypatch.setattr(os, "geteuid", lambda: 2001)
    monkeypatch.setenv("DSA_LONGBRIDGE_CLI_USER", "fixture")
    monkeypatch.setattr(pwd, "getpwnam", lambda _: SimpleNamespace(pw_uid=0, pw_gid=0, pw_dir=str(tmp_path)))
    with pytest.raises(PermissionError):
        LongbridgeDailyCLI().names(["AAPL"])
    nonexecutable = tmp_path / "data"
    nonexecutable.touch(mode=0o600)
    for path in ("relative", str(tmp_path), str(nonexecutable)):
        monkeypatch.setenv("DSA_LONGBRIDGE_CLI", path)
        with pytest.raises(ValueError):
            LongbridgeDailyCLI().names(["AAPL"])
    process.assert_not_called()


def test_unadjusted_us_bars_use_new_york_date_before_window_filtering(process):
    process.return_value.stdout = json.dumps([
        _bar("2026-12-25T02:00:00Z"), _bar("2026-12-24T02:00:00Z"), _bar("2026-12-24T21:00:00Z"),
    ])
    cli = LongbridgeDailyCLI()
    with pytest.raises(ValueError, match="unique"):
        cli.research_bars("NVDA", "2026-12-24", "2026-12-24", adjusted=False)
    bars = cli.research_bars("NVDA", "2026-12-23", "2026-12-23", adjusted=False)
    assert bars["date"].tolist() == ["2026-12-23"]
    assert bars.attrs["price_basis"] == "day"
    assert process.call_args.args[0][1:] == [
        "kline", "history", "NVDA.US", "--period", "day", "--start", "2026-12-23",
        "--end", "2026-12-23", "--adjust", "none", "--session", "intraday", "--format", "json",
    ]


@pytest.mark.parametrize("body", [b"{}", b"[]", b"bad data"])
def test_invalid_responses_do_not_produce_bars(process, body):
    process.return_value.stdout = body
    with pytest.raises(ValueError):
        LongbridgeDailyCLI().research_bars("600519", "2026-12-23", "2026-12-24", adjusted=True)


def test_daily_route_does_not_claim_realtime_credentials(process, monkeypatch):
    monkeypatch.setenv("LONGBRIDGE_PRIORITY", "-3")
    fetcher = LongbridgeFetcher()
    assert fetcher.priority == -3
    assert fetcher.has_configured_credentials() and fetcher.is_available_for_request("daily_data")
    assert not fetcher.is_available_for_request("realtime_quote")
    process.return_value.stdout = json.dumps([
        _bar("2026-12-23T16:00:00Z"), _bar("2026-12-22T16:00:00Z", "100"),
    ])
    daily = fetcher.get_daily_data("HK00700", "2026-12-23", "2026-12-24")
    assert daily.date.dt.strftime("%Y-%m-%d").tolist() == ["2026-12-23", "2026-12-24"]
    assert daily.amount.tolist() == [202000.5, 202000.5]
    assert daily.iloc[-1].pct_chg == pytest.approx(1)
    assert daily.iloc[-1].ma5 == 100.5 and daily.attrs["price_basis"] == "qfq"
    assert "forward" in process.call_args.args[0]
    monkeypatch.setenv("DSA_LONGBRIDGE_CLI", " ")
    monkeypatch.setenv("LONGBRIDGE_PRIORITY", "invalid")
    assert LongbridgeFetcher().priority == 5
    assert not fetcher.has_configured_credentials() and not fetcher.is_available_for_request("daily_data")


def test_timeout_uses_manager_fallback_without_exposing_child_output(process, caplog):
    process.side_effect = subprocess.TimeoutExpired("longbridge", timeout=20, stderr=b"sensitive-output")
    backup = SimpleNamespace(name="TencentFetcher", priority=5, get_daily_data=Mock(
        return_value=pd.DataFrame({"close": [100]}),
    ))
    DataFetcherManager.reset_daily_source_health()
    try:
        manager = DataFetcherManager(fetchers=[LongbridgeFetcher(), backup])
        _, source = manager.get_daily_data("NVDA", "2026-12-23", "2026-12-24")
        assert source == "TencentFetcher" and "sensitive-output" not in caplog.text
        process.assert_called_once()
        backup.get_daily_data.assert_called_once()
    finally:
        DataFetcherManager.reset_daily_source_health()


def test_history_quota_uses_only_visible_recent_candles(process):
    process.side_effect = [
        subprocess.CalledProcessError(1, 'fixture', stderr=b'{"error":{"code":301607}}'),
        SimpleNamespace(stdout=json.dumps([_bar("2026-12-23T21:00:00Z"), _bar("2026-12-24T21:00:00Z")])),
    ]
    data = LongbridgeDailyCLI().research_bars("AAPL", "2026-12-23", "2026-12-23", adjusted=True)
    assert data.date.tolist() == ["2026-12-23"]
    assert process.call_args.args[0][1:7] == ["kline", "AAPL.US", "--period", "day", "--count", "500"]


@pytest.mark.parametrize('stderr', [b'{"error":{"code":401}}', b'bad request'])
def test_daily_cli_unrelated_errors_do_not_retry(process, stderr):
    process.side_effect = subprocess.CalledProcessError(1, 'fixture', stderr=stderr)
    with pytest.raises(subprocess.CalledProcessError):
        LongbridgeDailyCLI().research_bars("AAPL", "2026-12-23", "2026-12-23", adjusted=False)
    process.assert_called_once()


@pytest.mark.parametrize("invalid", [
    {"open": 103}, {"open": 98}, {"close": 98}, {"close": 103},
    {"low": 0}, {"high": "inf"}, {"open": None}, {"volume": 0}, {"volume": -1},
    {"volume": "NaN"}, {"volume": "inf"},
])
def test_cli_rejects_whole_production_window_before_indicator_calculation(process, invalid):
    process.return_value.stdout = json.dumps([
        _bar("2026-12-22T21:00:00Z"), {**_bar("2026-12-23T21:00:00Z"), **invalid},
        _bar("2026-12-24T18:00:00Z"),
    ])
    with pytest.raises(DataFetchError, match="OHLCV"):
        LongbridgeFetcher().get_daily_data("NVDA", "2026-12-22", "2026-12-24")


def test_bad_open_forces_source_fallback_but_remains_a_gap_for_research(process):
    from src.services.research_market import normalize_bars

    process.return_value.stdout = json.dumps([
        _bar("2026-12-23T21:00:00Z"), {**_bar("2026-12-24T18:00:00Z"), "open": 103},
    ])
    bars = LongbridgeDailyCLI().research_bars("NVDA", "2026-12-23", "2026-12-24", adjusted=True)
    assert normalize_bars(bars, "2026-12-24").index.tolist() == ["2026-12-23"]
    replacement = pd.DataFrame({"date": ["2026-12-24"], "close": [102]})
    backup = SimpleNamespace(name="TencentFetcher", priority=5, get_daily_data=Mock(return_value=replacement))
    DataFetcherManager.reset_daily_source_health()
    try:
        manager = DataFetcherManager(fetchers=[LongbridgeFetcher(), backup])
        frame, source = manager.get_daily_data("NVDA", "2026-12-23", "2026-12-24")
        assert source == "TencentFetcher" and frame is replacement
        backup.get_daily_data.assert_called_once()
    finally:
        DataFetcherManager.reset_daily_source_health()
