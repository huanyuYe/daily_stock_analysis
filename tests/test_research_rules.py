"""Exchange-calendar and data-quality contracts for the technical event study."""

import json

import numpy as np
import pandas as pd
import pytest

from src.core.trading_calendar import get_exchange_calendar
from src.services.research_rules import HORIZONS, evaluate_rules


SIGNAL = "2026-11-25"  # Thanksgiving closes the NYSE the next day.
BREAKOUT = "20日放量突破"
STRENGTH = "20日相对强度转正"
WATCH = dict(market="us", scope="watch", origin="watchlist")


def _prices():
    days = get_exchange_calendar("XNYS").sessions_in_range("2026-09-01", "2026-12-31")
    daily = pd.DataFrame(
        dict(open=100., high=101., low=99., close=100., volume=100.),
        index=days.strftime("%Y-%m-%d"),
    )
    daily.attrs["price_basis"] = "qfq"
    stock = daily.copy()
    stock.loc[SIGNAL] = [100., 113., 99., 110., 150.]
    future = stock.index[stock.index > SIGNAL]
    stock.loc[future] = [120., 140., 100., 126., 100.]
    stock.loc[future[2], "close"] = 108.
    daily.loc[future] = [100., 106., 99., 103., 100.]
    return stock, daily, future


def _study(stock, index, end, **kwargs):
    return evaluate_rules(
        {"AAPL": WATCH}, {"AAPL": stock, "SPY": index}, {"us": end}, **kwargs,
    )


def _stat(result, days=3, rule=BREAKOUT):
    return next(s for s in result["stats"] if s["days"] == days and s["rule"] == rule)


def test_signal_at_cutoff_sees_no_future_bars_and_uses_previous_high_and_volume():
    stock, index, _ = _prices()
    result = _study(stock, index, SIGNAL)
    assert result == _study(stock.loc[:SIGNAL], index.loc[:SIGNAL], SIGNAL)
    assert set(result["current"]["AAPL"]) == {
        "MA5/10放量金叉", "MA10/20金叉", BREAKOUT, "MACD金叉", STRENGTH,
    }
    assert not result["events"]
    for days in HORIZONS:
        row = _stat(result, days)
        assert row["pending"] == 1 and row["n"] == row["missing"] == 0
        assert row["mean"] is row["win"] is row["worst"] is row["excess"] is None
    stock.loc[SIGNAL, "volume"] = 149.9
    current = _study(stock, index, SIGNAL)["current"]["AAPL"]
    assert BREAKOUT not in current and "MA5/10放量金叉" not in current
    assert "MA10/20金叉" in current


def test_next_open_across_holiday_exact_horizons_costs_and_benchmark():
    stock, index, future = _prices()
    result = _study(stock, index, future[19])
    events = {e["days"]: e for e in result["events"] if e["rule"] == BREAKOUT}
    assert sorted(events) == [1, 3, 5, 10, 20]
    for days in HORIZONS:
        event = events[days]
        assert event["day"] == SIGNAL and event["entry_day"] == "2026-11-27"
        assert event["exit_day"] == future[days - 1]
        assert event["net"] == (-10.2 if days == 3 else 4.8)
        assert event["excess"] == (-13.2 if days == 3 else 1.8)
        stats = _stat(result, days)
        assert stats["n"] == stats["excess_n"] == 1
        assert stats["mean"] == stats["worst"] == event["net"]
        assert stats["win"] == (0 if days == 3 else 100)
    assert _stat(_study(stock, index, future[2], cost_bps=25))["mean"] == -10.5
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize("problem", ["absent", "duplicate", "halt", "invalid_price", "infinite"])
def test_interior_gap_is_not_skipped_or_forward_filled(problem):
    stock, index, future = _prices()
    bad = future[1]
    if problem == "absent":
        stock = stock.drop(bad)
    elif problem == "duplicate":
        stock = pd.concat([stock, stock.loc[[bad]]])
    elif problem == "halt":
        stock.loc[bad, "volume"] = 0
    elif problem == "invalid_price":
        stock.loc[bad, "high"] = 1
    else:
        stock.loc[bad, "open"] = float("inf")
    result = _study(stock, index, future[4])
    assert _stat(result, 1)["n"] == 1
    for days in (3, 5):
        assert _stat(result, days)["missing"] == 1
        assert _stat(result, days)["n"] == 0
    assert _stat(result, 10)["pending"] == 1
    paired = _stat(_study(index, stock, future[4]), 3, "MA10/20金叉")
    assert paired["n"] == 1 and paired["excess_n"] == 0 and paired["excess"] is None


def test_multiday_pair_requires_equal_price_basis_and_uninterrupted_relative_window():
    stock, index, future = _prices()
    index.attrs["price_basis"] = "day"
    result = _study(stock, index, future[2])
    assert _stat(result, 1)["excess"] == 1.8
    assert _stat(result, 3)["mean"] == -10.2 and _stat(result, 3)["excess"] is None
    assert STRENGTH not in _study(stock, index, SIGNAL)["current"]["AAPL"]
    index.attrs["price_basis"] = "qfq"
    gap = stock.loc[:SIGNAL].index[-10]
    assert STRENGTH not in _study(stock, index.drop(gap), SIGNAL)["current"]["AAPL"]
    # Restart recursive indicators after the gap, not after 35 nonconsecutive rows.
    assert _study(stock.drop(gap), index, SIGNAL)["current"]["AAPL"] == []
    assert _study(stock.loc[:SIGNAL], index, future[0])["current"]["AAPL"] == []


def test_rsi_recovery_and_shrinking_volume_at_rising_support():
    stock, index, _ = _prices()
    stock = stock.loc[:SIGNAL].copy()
    for trend, bounce, expected in [
        (-0.2, 3, "RSI12超卖回升"), (0.2, -0.3, "MA10缩量回踩")
    ]:
        close = 100 + np.arange(len(stock)) * trend
        close[-1] = close[-2] + bounce
        stock["close"] = stock["open"] = close
        stock["low"], stock["high"] = close - 1, close + 1
        stock.loc[SIGNAL, "volume"] = 70
        assert expected in _study(stock, index, SIGNAL)["current"]["AAPL"]


def test_local_benchmarks_and_holidays_with_distinct_china_and_hong_kong_exits():
    dates = {"cn": "2026-12-28", "hk": "2026-12-28"}
    pool, bars = {}, {}
    for market, exchange, code, benchmark, price in (
        ("cn", "XSHG", "600000", "510300", 101.),
        ("hk", "XHKG", "HK00700", "HK02800", 102.),
    ):
        pool[code] = {**WATCH, "market": market}
        days = get_exchange_calendar(exchange).sessions_in_range("2026-10-12", dates[market])
        prices = pd.DataFrame(
            dict(open=100., high=105., low=99., close=100., volume=100.),
            index=days.strftime("%Y-%m-%d"),
        )
        bars[benchmark] = prices.copy()
        bars[benchmark].loc["2026-12-25":, "close"] = price
        prices.loc["2026-12-24"] = [100., 115., 99., 110., 200.]
        prices.loc["2026-12-25":, "close"] = 100.2
        bars[code] = prices
    result = evaluate_rules(pool, bars, dates)
    events = {e["market"]: e for e in result["events"] if e["rule"] == BREAKOUT}
    assert events["cn"]["entry_day"] == "2026-12-25"
    assert events["hk"]["entry_day"] == "2026-12-28"
    assert events["cn"]["excess"] == -1 and events["hk"]["excess"] == -2
    assert all(s["win"] == 0 for s in result["stats"] if s["n"])


def test_rotating_pool_scores_today_only_and_event_preview_never_caps_stats():
    stock, index, future = _prices()
    pool = {
        "WATCH": WATCH, "CAT": dict(market="us", scope="pool", origin="catalog"),
        "RANDOM": dict(market="us", scope="pool", origin="tushare"),
        "OLD": dict(market="us", scope="history", origin="archive"),
    }
    bars = {code: stock for code in pool} | {"SPY": index}
    now = evaluate_rules(pool, bars, {"us": SIGNAL})
    assert all(BREAKOUT in now["current"][code] for code in pool)
    later = evaluate_rules(pool, bars, {"us": future[0]})
    assert {e["code"] for e in later["events"]} == {"CAT", "WATCH"}
    assert {s["scope"] for s in later["stats"]} == {"pool", "watch"}
    many = {f"SYM{i}": WATCH for i in range(12)}
    rows = evaluate_rules(many, dict.fromkeys(many, stock), {"us": future[0]})
    assert _stat(rows, 1)["n"] == 12
    assert _stat(rows, 1)["excess"] is None
    assert len([e for e in rows["events"] if e["rule"] == BREAKOUT]) == 10


def test_recent_events_keep_independent_previews_for_each_scope_rule_and_horizon():
    stock, index, future = _prices()
    pool = {
        **{f"W{i:02}": WATCH for i in range(12)},
        **{f"C{i:02}": dict(market="us", scope="pool", origin="catalog") for i in range(12)},
    }
    bars = dict.fromkeys(pool, stock) | {"SPY": index}
    result = evaluate_rules(pool, bars, {"us": future[19]})
    for scope in ("watch", "pool"):
        for rule in (BREAKOUT, STRENGTH):
            for days in HORIZONS:
                rows = [
                    row for row in result["events"]
                    if (row["scope"], row["rule"], row["days"]) == (scope, rule, days)
                ]
                assert len(rows) == 10
                assert len({(row["code"], row["day"]) for row in rows}) == 10
                assert all(row["basis"] == "qfq" and row["excess"] is not None for row in rows)
                summary = next(
                    row for row in result["stats"]
                    if (row["scope"], row["rule"], row["days"]) == (scope, rule, days)
                )
                assert summary["n"] == summary["excess_n"] >= 12


@pytest.mark.parametrize("cost", [True, -1, float("nan"), 10000])
def test_invalid_transaction_costs(cost):
    with pytest.raises(ValueError, match="cost_bps"):
        evaluate_rules({}, {}, {}, cost_bps=cost)
