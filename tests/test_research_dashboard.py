"""Offline research pipeline, publication ledger and private CLI output."""

from datetime import datetime, timedelta
import json
import os
import sys
from types import SimpleNamespace

import pandas as pd
import pytest

from scripts import run_stock_research as cli
from src.core.trading_calendar import get_exchange_calendar
from src.services import research_dashboard as dashboard
from src.services import research_market as market


NOW = datetime.fromisoformat("2026-11-26T15:30:00+08:00")  # Shanghai closed, HK still trading.
DATES = {"cn": "2026-11-26", "hk": "2026-11-25", "us": "2026-11-25"}


def _fixture(root, monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("Offline research attempted a provider call")

    monkeypatch.setattr("src.brokers.futu.portfolio.load_futu_stock_codes", unexpected)
    monkeypatch.setattr(market, "cn_snapshot", unexpected)
    monkeypatch.setattr(market.LongbridgeDailyCLI, "research_bars", unexpected)
    monkeypatch.setattr(market.LongbridgeDailyCLI, "names", unexpected)
    monkeypatch.setattr(market.TencentFetcher, "research_bars", unexpected)
    catalog = root / "catalog.csv"
    catalog.write_text(
        "market,code,name,sector,kind\ncn,510300,沪深300,宽基,etf\nhk,HK02800,盈富基金,宽基,etf\n"
        "us,SPY,SPDR,宽基,etf\nus,ABC,Example,工业,stock\nus,DEF,Example2,工业,stock\n", encoding="utf-8",
    )
    cache = root / "cache"
    (cache / "bars").mkdir(parents=True)
    days = get_exchange_calendar("XNYS").sessions_window(DATES["us"], -66).strftime("%Y-%m-%d")
    for code in ("ABC", "DEF", "SPY"):
        rows = [[day, 100, 111, 98, 100 + i % 2, 1e6, None, None, None] for i, day in enumerate(days)]
        if code == "ABC":
            del rows[-7]  # MA5 still available, longer windows have a gap.
        data = dict(basis="qfq", source="cached", rows=rows)
        (cache / "bars" / f"{code}.json").write_text(json.dumps(data))
    db = root / "empty.db"
    db.touch()
    reports = root / "reports"
    archive = reports / "us" / "postmarket" / "report_20261125.md"
    archive.parent.mkdir(parents=True)
    archive.write_text("## 分析结果摘要\n⚪ **样本(ABC)**: 观望 | 评分 58 | 震荡", encoding="utf-8")
    os.utime(archive, (NOW.timestamp(), NOW.timestamp()))
    return dict(now=NOW, reports=reports, database=db, catalog=catalog, cache=cache, watchlist=["ABC"], offline=True)


def test_full_offline_dashboard_uses_market_closes_and_contiguous_mas(tmp_path, monkeypatch):
    options = _fixture(tmp_path, monkeypatch)
    data = dashboard.build_research(**options)
    assert data["dates"] == DATES and data["portfolio"] == "offline"
    assets = {r["code"]: r for r in data["assets"]}
    watch = assets["ABC"]
    assert watch["fresh"] and watch["ma5"] == 100.6 and watch["ma10"] is watch["ma20"] is None
    assert assets["DEF"]["ma10"] == assets["DEF"]["ma20"] == 100.5
    assert not assets["510300"]["fresh"] and assets["510300"]["day"] is None
    assert data["rotation"]["us"]["n"] == 1 and data["eligible"]["us"] == 2
    assert data["picks"] and not data["forward"] and not (options["cache"] / "draws").exists()
    event, = data["actions"]
    row = dict(zip(data["columns"], event))
    assert row["source"] == "archive" and row["code"] == "ABC" and data["profile"] == {"report": 1}
    json.dumps(data, allow_nan=False)


@pytest.mark.parametrize("option,value", [("now", NOW.replace(tzinfo=None)), ("cost_bps", -1),
                                          ("cost_bps", 101), ("sample", 0), ("sample", 257)])
def test_rejects_invalid_settings_before_loading_data(tmp_path, monkeypatch, option, value):
    options = _fixture(tmp_path, monkeypatch)
    options[option] = value
    with pytest.raises(ValueError, match="Invalid research"):
        dashboard.build_research(**options)


def test_portfolio_cache_only_extends_us_and_hk_and_survives_read_failure(tmp_path, monkeypatch):
    def unavailable():
        raise TimeoutError

    provider = "src.brokers.futu.portfolio.load_futu_stock_codes"
    monkeypatch.setattr(provider, unavailable)
    assert dashboard.watch_codes(["000001"], tmp_path, offline=False) == ({"000001"}, "unavailable")
    monkeypatch.setattr(provider, lambda: ["HK00700", "QQQ", "600000"])
    expected = {"000001", "HK00700", "QQQ"}
    assert dashboard.watch_codes(["000001"], tmp_path, offline=False) == (expected, "ok")
    monkeypatch.setattr(provider, unavailable)
    assert dashboard.watch_codes(["000001"], tmp_path, offline=False) == (expected, "cached")
    assert dashboard.watch_codes(["000001"], tmp_path, offline=True) == (expected, "offline")


def test_ledger_freezes_first_publication_and_excludes_future_or_stale_draws(tmp_path):
    day = DATES["us"]
    dates = {"us": day}
    pool = {code: dict(scope="pool") for code in ("ABC", "DEF")}
    picks = [dict(code="ABC", market="us")]
    alternative = [dict(code="DEF", market="us")]
    bars = dict.fromkeys(pool, pd.DataFrame(dict(close=[100.]), index=[day]))
    ledger = dashboard._discovery_ledger
    pending = {}
    selected, forward = ledger(tmp_path, NOW, dates, pool, picks, bars, 10, False, pending=pending)
    assert not (tmp_path / "draws").exists()
    dashboard.publish_research(tmp_path / "index.html", "__RESEARCH_JSON__", {}, pending)
    assert selected == picks and forward[0]["status"] == "pending" and forward[0]["net"] is None
    path = tmp_path / "draws" / f"us-{day}.json"
    original = path.read_bytes()
    assert ledger(tmp_path, NOW, dates, pool, alternative, bars, 10, False)[0] == picks
    assert ledger(tmp_path, NOW - timedelta(minutes=1), dates, pool, alternative, bars, 10, True) == ([], [])
    assert path.read_bytes() == original
    bars["ABC"] = bars["ABC"].rename(index={day: "2026-11-24"})
    assert not ledger(tmp_path, NOW, dates, pool, alternative, bars, 10, True)[0]
    days = get_exchange_calendar("XNYS").sessions_in_range("2026-11-27", "2026-12-03").strftime("%Y-%m-%d")
    bars["ABC"] = pd.DataFrame(dict(open=100., high=111., low=97., close=110., volume=1e6), index=days)
    _, forward = ledger(tmp_path, NOW + timedelta(days=9), {"us": days[-1]}, pool, [], bars, 10, True)
    assert forward[0]["status"] == "ok" and forward[0]["net"] == 9.8


def test_past_picks_keep_research_only_scope_and_respect_exclusions(tmp_path):
    draws = tmp_path / "draws"
    draws.mkdir()
    for age, codes in [(19, ["OLD"]), (3, ["RECENT", "REMOVED", "WATCH"]), (-1, ["FUTURE"])]:
        data = dict(as_of=(NOW - timedelta(days=age)).isoformat(), picks=[dict(code=x, market="us") for x in codes])
        (draws / f"{age}.json").write_text(json.dumps(data))
    (tmp_path / "exclude.txt").write_text("removed")
    pool = {"WATCH": dict(scope="watch"), "OLD": dict(scope="history", intraday=True)}
    dashboard._follow_previous(tmp_path, pool, NOW)
    assert {k: v["scope"] for k, v in pool.items()} == {"WATCH": "watch", "OLD": "follow", "RECENT": "follow"}
    assert pool["OLD"]["intraday"] and pool["OLD"]["follow_until"] < DATES["us"]
    assert pool["RECENT"]["follow_until"] > DATES["us"]


def test_html_payload_cannot_close_script_and_requires_one_placeholder():
    payload = {"name": "</script><img src=x>&中文"}
    marker = "__RESEARCH_JSON__"
    safe = dashboard.as_html(marker, payload)
    assert not set("<>&").intersection(safe) and json.loads(safe) == payload
    for bad in ("", marker * 2):
        with pytest.raises(ValueError, match="placeholder"):
            dashboard.as_html(bad, payload)
    with pytest.raises(ValueError):
        dashboard.as_html(marker, {"invalid": float("nan")})


@pytest.fixture
def command(tmp_path, monkeypatch):
    options = _fixture(tmp_path, monkeypatch)
    config = SimpleNamespace(stock_list=options["watchlist"], database_path=options["database"])
    monkeypatch.setattr("src.config.get_config", lambda: config)
    monkeypatch.setattr(cli, "datetime", SimpleNamespace(now=lambda tz: NOW))
    output = tmp_path / "private" / "report.html"
    args = ["run_stock_research.py", "--offline", "--cache", str(options["cache"]),
            "--catalog", str(options["catalog"]), "--reports", str(options["reports"]),
            "--cost-bps", "12", "--sample", "4", "--output", str(output)]
    monkeypatch.setattr(sys, "argv", args)
    mask = os.umask(0o077) if os.name == "posix" else None
    try:
        yield output, options["cache"]
    finally:
        if mask is not None:
            os.umask(mask)


def test_cli_atomic_private_publication_retains_previous_if_subscriptions_stale(command, capsys):
    output, cache = command
    cli.main()
    summary = json.loads(capsys.readouterr().out)
    assert summary["cutoffs"] == DATES and summary["watch"] == summary["signals"] == 1
    before = output.read_text(encoding="utf-8")
    assert "__RESEARCH_JSON__" not in before
    payload = before.partition('type="application/json">')[2].partition("</script>")[0]
    assert json.loads(payload)["cost"] == 12
    if os.name == "posix":
        assert output.stat().st_mode & 0o077 == 0
    (cache / "bars" / "ABC.json").unlink()
    with pytest.raises(RuntimeError, match="No current subscriptions"):
        cli.main()
    assert output.read_text(encoding="utf-8") == before and not list(output.parent.glob(".pending-*"))


def test_cli_rejects_non_html_destinations(command):
    output, _ = command
    sys.argv[-1] = str(output.with_suffix(".txt"))
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2 and not output.parent.exists()


@pytest.mark.skipif(os.name != "posix", reason="flock is POSIX-specific")
def test_cli_rejects_overlapping_refresh(command):
    import fcntl

    output, cache = command
    with (cache / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(BlockingIOError):
            cli.main()
    assert not output.exists()


def test_pending_samples_do_not_survive_failed_publication(tmp_path, monkeypatch):
    page = tmp_path / "index.html"
    page.write_text("prior")
    pending = {tmp_path / "draws" / "example.json": {"picks": ["ABC"]}}
    with pytest.raises(ValueError):
        dashboard.publish_research(page, "missing marker", {}, pending)
    original_write = dashboard.write_atomic

    def fail_output(path, body):
        if path == page:
            raise OSError("insufficient disk space")
        original_write(path, body)

    monkeypatch.setattr(dashboard, "write_atomic", fail_output)
    with pytest.raises(OSError):
        dashboard.publish_research(page, "__RESEARCH_JSON__", {}, pending)
    assert page.read_text() == "prior" and not next(iter(pending)).exists()


def test_realized_draw_remains_visible_after_rolling_history_expires(tmp_path):
    day = DATES["us"]
    pool = {"ABC": dict(scope="pool")}
    picks = [dict(code="ABC", market="us", bucket="同业对照")]
    bars = {"ABC": pd.DataFrame(dict(close=[100.]), index=[day])}
    ledger = dashboard._discovery_ledger
    pending = {}
    ledger(tmp_path, NOW, {"us": day}, pool, picks, bars, 10, False, pending=pending)
    dashboard.publish_research(tmp_path / "index.html", "__RESEARCH_JSON__", {}, pending)
    days = get_exchange_calendar("XNYS").sessions_in_range("2026-11-27", "2026-12-03").strftime("%Y-%m-%d")
    bars["ABC"] = pd.DataFrame(dict(open=100., high=111., low=97., close=110., volume=1e6), index=days)
    pending = {}
    _, results = ledger(tmp_path, NOW + timedelta(days=9), {"us": days[-1]}, {}, [], bars, 10, False, pending=pending)
    dashboard.publish_research(tmp_path / "index.html", "__RESEARCH_JSON__", {}, pending)
    assert results[0]["net"] == 9.8 and results[0]["bucket"] == "同业对照"
    later = NOW + timedelta(days=490)
    retired = {}
    dashboard._follow_previous(tmp_path, retired, later)
    assert not retired
    _, restored = ledger(tmp_path, later, {"us": "2028-03-15"}, {}, [], {}, 20, True)
    assert restored[0]["net"] == 9.6 and restored[0]["exit_day"] == days[-1]
    _, past = ledger(tmp_path, NOW, {"us": day}, {}, [], {}, 10, True)
    assert past[0]["status"] == "pending" and past[0]["net"] is None


def test_frozen_cutoff_cannot_cross_a_market_close(tmp_path, monkeypatch):
    options = _fixture(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="market closed"):
        dashboard.build_research(**options, clock=lambda: NOW + timedelta(hours=2))


def test_rotation_signal_anchor_is_committed_only_with_generated_page(tmp_path, monkeypatch):
    options = _fixture(tmp_path, monkeypatch)
    data = dashboard.build_research(**options)
    pending = {}
    cache = options["cache"]
    assert not (cache / "rotation").exists()
    monkeypatch.setattr(dashboard, "replay_rotation", lambda *a, **kw: data["rotation"])
    dashboard._rotation(cache, {}, {}, DATES, 10, pending)
    path = cache / "rotation" / "us.json"
    assert pending[path]["signal_day"] == data["rotation"]["us"]["curve"][0]["signal_day"]
    dashboard.publish_research(tmp_path / "index.html", "__RESEARCH_JSON__", {}, pending)
    assert json.loads(path.read_text()) == pending[path]


def test_exclusions_override_only_extra_holdings_online_and_offline(tmp_path, monkeypatch):
    (tmp_path / "exclude.txt").write_text("abc HK00700")
    monkeypatch.setattr("src.brokers.futu.portfolio.load_futu_stock_codes", lambda: ["ABC", "HK00700", "MSFT"])
    for offline in (False, True):
        watched, _ = dashboard.watch_codes(["HK00700"], tmp_path, offline=offline)
        assert watched == {"HK00700", "MSFT"}


def test_watch_counts_observed_sessions_and_buy_days_without_imputing_missing_days():
    pool = {"ABC": {"scope": "watch"}, "DEF": {"scope": "watch"}, "SPY": {"scope": "pool"}}
    events = [
        dict(code="ABC", market="us", day=day, action=action)
        for day, action in [
            ("2026-01-01", "buy"), ("2026-11-21", "buy"), ("2026-11-23", "watch"),
            ("2026-11-24", "reduce"), ("2026-11-25", "buy"), ("2026-11-25", "add"),
        ]
    ]
    dashboard._watch_activity(DATES, pool, events)
    assert pool["ABC"] == dict(scope="watch", observed=3, active_days=2, entry_days=1, last_observed="2026-11-25")
    assert pool["DEF"]["observed"] == 0 and pool["DEF"]["last_observed"] is None
    assert "observed" not in pool["SPY"]
