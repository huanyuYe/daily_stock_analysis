"""Price movement after a recommendation, without fill or short-sale assumptions."""

from __future__ import annotations

import pandas as pd
import pytest

from src.services.research_outcomes import evaluate_actions


def _signal(**values):
    row = dict(
        code="600000", market="cn", as_of="2026-12-25T16:01:00+08:00",
        phase="postmarket", action="buy", score=63, horizon="3d",
    )
    return {**row, **values}


CN_DAYS = ["2026-12-25", "2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31"]


def _bars(days=CN_DAYS, close=105.0):
    return pd.DataFrame({
        "open": 100.0, "close": close, "high": 110.0, "low": 90.0, "volume": 50000,
        "raw_high": 204.0, "raw_low": 192.0, "raw_close": 202.0,
    }, index=days)


def _evaluate(signals, bars, cutoff=CN_DAYS[-1], **kwargs):
    return evaluate_actions(signals, bars, dict.fromkeys(("cn", "hk", "us"), cutoff), **kwargs)


def test_three_sessions_after_close_use_next_open_and_exact_exit_without_looking_ahead():
    prices = _bars()
    prices.loc["2026-12-28", "open"] = 105.0
    prices.loc["2026-12-30", "close"] = 94.5
    prices.loc["2026-12-31", "close"] = 108.0
    market = _bars(close=101)
    actions = ["buy", "add", "sell", "reduce", "hold", "watch", "alert", "avoid"]
    rows = _evaluate([_signal(action=a) for a in actions], {"600000": prices, "510300": market})
    assert len(rows) == len(actions)
    for row in rows:
        assert row["status"] == "ok" and row["basis"] == "open"
        assert row["entry_day"] == "2026-12-28" and row["exit_day"] == "2026-12-30"
        assert row["raw"] == -10 and row["excess"] == -11
    assert [r["effect"] for r in rows] == [-10.1, -10.1, 9.9, 9.9, None, None, None, None]


@pytest.mark.parametrize("failure", ["absent", "halt", "duplicate", "invalid"])
def test_gap_invalidates_the_window_instead_of_shifting_the_exit(failure):
    prices = _bars()
    if failure == "absent":
        prices = prices.drop("2026-12-29")
    elif failure == "halt":
        prices.loc["2026-12-29", "volume"] = 0
    elif failure == "duplicate":
        prices = pd.concat([prices, prices.loc[["2026-12-29"]]])
    else:
        prices.loc["2026-12-29", "close"] = float("nan")
    row, = _evaluate([_signal()], {"600000": prices})
    assert row["status"] == "missing" and row["exit_day"] == "2026-12-30"
    assert row["raw"] is row["excess"] is row["effect"] is None
    row, = _evaluate([_signal()], {"600000": _bars(), "510300": prices})
    assert row["status"] == "ok" and row["excess"] is None


def test_incomplete_window_is_pending_even_when_future_data_is_present():
    row, = _evaluate([_signal()], {"600000": _bars()}, cutoff="2026-12-29")
    assert row["status"] == "pending" and row["exit_day"] == "2026-12-30"
    assert row["raw"] is row["effect"] is row["excess"] is None


def test_overnight_excess_requires_the_same_price_basis_but_intraday_does_not():
    prices, benchmark = _bars(), _bars(close=103)
    prices.attrs["price_basis"] = "qfq"
    benchmark.attrs["price_basis"] = "day"
    before_open = _signal(phase="premarket", as_of="2026-12-25T01:00:00Z", horizon="intraday")
    cross, intraday = _evaluate([_signal(), before_open], {"600000": prices, "510300": benchmark})
    assert cross["raw"] == 5 and cross["excess"] is None
    assert intraday["excess"] == 2
    benchmark.attrs["price_basis"] = "qfq"
    row, = _evaluate([_signal()], {"600000": prices, "510300": benchmark})
    assert row["excess"] == 2


def test_publication_time_overrides_intended_phase_and_requires_unadjusted_intraday_marks():
    def at(t):
        return _signal(phase="premarket", horizon="intraday", as_of=f"2026-12-25T{t}+08:00", anchor_price=200.0)

    rows = _evaluate(
        [at("09:29:59"), at("09:30:00"), at("12:00:00"), at("15:00:00")],
        {"600000": _bars(), "510300": _bars(close=103)}, cost_bps=20,
    )
    early, opening, lunch, late = rows
    assert early["basis"] == "open" and early["entry_day"] == early["exit_day"] == "2026-12-25"
    assert (early["raw"], early["effect"], early["excess"]) == (5.0, 4.8, 2.0)
    for row in (opening, lunch):
        assert row["basis"] == "reference"
        assert (row["raw"], row["effect"], row["excess"]) == (1.0, 0.8, None)
    assert late["status"] == "late" and late["raw"] is None


@pytest.mark.parametrize("anchor", [None, 0, float("nan"), 100, 205, 191.99])
def test_reference_outside_same_day_unadjusted_range_is_not_tradable(anchor):
    signal = _signal(as_of="2026-12-25T02:00:00Z", phase="intraday", horizon="intraday", anchor_price=anchor)
    row, = _evaluate([signal], {"600000": _bars()})
    assert row["status"] == "missing" and row["effect"] is None
    row, = _evaluate([{**signal, "anchor_price": 200}], {"600000": _bars().drop(columns="raw_close")})
    assert row["status"] == "missing" and row["raw"] is None


def test_new_york_early_close_and_holidays_use_actual_exchange_dates():
    signals = [
        _signal(code="AAPL", market="us", as_of="2026-11-26T05:10:00+08:00"),
        _signal(code="AAPL", market="us", as_of="2026-11-26T14:00:00Z", horizon="intraday"),
        _signal(code="AAPL", market="us", as_of="2026-11-27T18:00:00Z", horizon="intraday"),
        _signal(code="HK00700", market="hk", as_of="2026-12-24T04:00:00Z", horizon="intraday"),
    ]
    days = ["2026-11-27", "2026-11-30", "2026-12-01"]
    first, holiday, us_late, hk_late = _evaluate(signals, {"AAPL": _bars(days), "SPY": _bars(days, 101)})
    assert first["day"] == "2026-11-25" and first["status"] == "ok"
    assert first["entry_day"] == days[0] and first["exit_day"] == days[-1]
    assert first["excess"] == 4
    assert holiday["status"] == "closed"
    assert us_late["status"] == hk_late["status"] == "late"


def test_first_strictly_future_open_includes_today_only_before_the_open():
    signals = [
        _signal(as_of="2026-12-25T01:29:59+00:00", horizon="1d"),
        _signal(as_of="2026-12-25T01:30:00+00:00", horizon="1d"),
        _signal(as_of="2026-12-26T12:00:00+08:00", horizon="1d"),
    ]
    rows = _evaluate(signals, {"600000": _bars()})
    assert [row["entry_day"] for row in rows] == ["2026-12-25", "2026-12-28", "2026-12-28"]
    assert all(row["status"] == "ok" for row in rows)


def test_a_share_signal_crosses_new_year_using_the_shared_exchange_calendar():
    signal = _signal(as_of="2026-12-30T16:30:00+08:00")
    sessions = ["2026-12-31", "2027-01-04", "2027-01-05"]
    row, = _evaluate([signal], {"600000": _bars(sessions)}, cutoff="2027-01-05")
    assert row["status"] == "ok"
    assert row["entry_day"] == sessions[0] and row["exit_day"] == sessions[-1]


def test_fail_closed_for_unverifiable_times_or_horizons():
    signals = [
        _signal(as_of="2026-12-25T16:00:00"), _signal(horizon=None),
        _signal(horizon="swing"), _signal(as_of="2222-12-01T16:01:00+08:00"),
    ]
    rows = _evaluate(signals, {"600000": _bars()})
    assert [row["status"] for row in rows] == ["invalid", "unsupported", "unsupported", "calendar"]
    assert all(row["raw"] is None and row["effect"] is None for row in rows)


@pytest.mark.parametrize("cost", [-1, 10000, float("nan"), True])
def test_invalid_cost_fails_before_evaluation(cost):
    with pytest.raises(ValueError, match="cost_bps"):
        _evaluate([_signal()], {}, cost_bps=cost)
