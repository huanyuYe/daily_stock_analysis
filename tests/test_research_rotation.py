"""Calendar, information and portfolio boundaries of the discovery replay."""

import json

import pandas as pd
import pytest

from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar
from src.services import research_selection
from src.services.research_rotation import _uniform_weights, replay_rotation


STOCK = dict(market="us", scope="pool", origin="catalog", name="Example", sector="消费", kind="stock")


def _bars(market="us"):
    calendar = get_exchange_calendar(MARKET_EXCHANGE[market])
    days = calendar.sessions_in_range("2026-09-01", "2026-12-31").strftime("%Y-%m-%d")
    daily = pd.DataFrame(
        dict(open=100., high=120., low=90., close=[101. - i % 2 for i in range(len(days))], volume=1e6),
        index=days,
    )
    daily.attrs["price_basis"] = "qfq"
    daily.loc[days[61:66], "close"] = [98., 92., 98., 106., 110.]
    daily.loc[days[66:71], "close"] = [101., 102., 103., 107., 110.]
    return daily


def _run(asset, index, pos=65, **kwargs):
    return replay_rotation(
        {"ABC": STOCK}, {"ABC": asset, "SPY": index}, {"us": index.index[pos]}, **kwargs,
    )["us"]


def test_next_open_after_holiday_cash_costs_and_intra_period_drawdown():
    daily = _bars()
    result = _run(daily, daily)
    point, = result["curve"]
    assert result["status"] == "ok" and result["n"] == result["pending"] == 1
    assert result["missing"] == 0 and result["draws"] >= 30 and not result["mixed_basis"]
    assert point["signal_day"] == "2026-11-25" and point["entry_day"] == "2026-11-27"
    assert point["day"] == "2026-12-03" and point["codes"] == ["ABC"]
    assert point["buckets"] == ["跨行业探索"]
    assert result["idle"] == result["random_idle"] == 75
    # Entry 100 (signal close 101), exit 110. Two 10bp fees on invested capital only.
    assert result["strategy"] == result["random"] == 2.45 and result["benchmark"] == 9.8
    # Day 2 closes at 92. Only the entry fee has been incurred by then.
    assert result["drawdown"] == result["random_drawdown"] == -2.025
    assert result["benchmark_drawdown"] == -8.1
    assert _run(daily, daily, cost_bps=0)["strategy"] == 2.5
    json.dumps(result, allow_nan=False)


def test_compounds_non_overlapping_windows_and_preserves_past_curve():
    daily = _bars()
    previous = _run(daily, daily)
    assert previous == _run(daily.iloc[:66], daily.iloc[:66])
    result = _run(daily, daily, 70)
    first, second = result["curve"]
    assert first == previous["curve"][0] and first["day"] == second["signal_day"]
    assert second["entry_day"] == daily.index[66]
    assert result["strategy"] == pytest.approx((1.0245 ** 2 - 1) * 100)
    assert result["benchmark"] == pytest.approx((1.098 ** 2 - 1) * 100)
    benchmark = daily.copy()
    benchmark.attrs["price_basis"] = "day"
    assert _run(daily, benchmark)["mixed_basis"]


@pytest.mark.parametrize("trim", [1, 5, 6])
def test_saved_signal_anchor_preserves_rolling_grid_across_exchange_holidays(trim):
    daily = _bars()
    baseline = _run(daily, daily, 80)
    anchor = baseline["curve"][0]["signal_day"]
    assert anchor == "2026-11-25"
    trimmed = daily.iloc[trim:]
    result = replay_rotation(
        {"ABC": STOCK}, {"ABC": trimmed, "SPY": trimmed}, {"us": daily.index[81]}, anchors={"us": anchor},
    )["us"]
    previous = [p for p in baseline["curve"] if p["signal_day"] >= trimmed.index[60]]
    assert previous and result["n"] == len(previous)
    for new, old in zip(result["curve"], previous):
        for field in ("signal_day", "entry_day", "day", "codes", "buckets"):
            assert new[field] == old[field]
    # The curve is rebased at the first remaining window, with its original picks.
    prior = baseline["curve"][-len(previous) - 1]
    for key in ("strategy", "random", "matched", "benchmark"):
        assert (1 + prior[key] / 100) * (1 + result[key] / 100) == pytest.approx(1 + baseline[key] / 100)


def test_anchor_disallows_backfilled_signals_and_nontrading_sessions():
    daily = _bars()
    anchor = {"us": daily.index[65]}
    result = _run(daily, daily, 70, anchors=anchor)
    assert [p["signal_day"] for p in result["curve"]] == [daily.index[65]]
    assert _run(daily, daily, 64, anchors=anchor)["n"] == 0
    with pytest.raises(ValueError, match="trading session"):
        _run(daily, daily, 70, anchors={"us": "2026-11-26"})


def test_matched_random_uses_actual_investment_ratio_before_compounding():
    winning = _bars()
    losing = winning.copy()
    losing.loc[losing.index[65], "close"] = 90.
    result = replay_rotation(
        {"ABC": STOCK, "DEF": STOCK}, {"ABC": winning, "DEF": losing, "SPY": winning},
        {"us": winning.index[70]},
    )["us"]
    first, second = result["curve"]
    # Uniform invests two slots; the strategy can fill only one. The same
    # random basket is scaled by 1/2, paying both fees on invested capital.
    assert first["idle"] == 75 and first["random_idle"] == 50
    assert first["random"] == -0.1 and first["matched"] == -0.05
    assert result["matched"] == second["matched"] == pytest.approx((.9995 * 1.0245 - 1) * 100)
    assert result["matched_drawdown"] == -2.025 and result["random_drawdown"] == -4.05


def test_matched_line_keeps_all_cash_when_no_strategy_slot_can_be_filled():
    daily = _bars()
    result = replay_rotation(
        {"ABC": dict(STOCK, sector="未分类")}, {"ABC": daily, "SPY": daily}, {"us": daily.index[65]},
    )["us"]
    assert result["random"] == 2.45 and result["idle"] == 100
    assert result["matched"] == result["matched_drawdown"] == result["strategy"] == 0


def test_only_watch_and_catalog_visible_to_selection_once_per_mature_window(monkeypatch):
    daily = _bars()
    pool = {
        "ABC": STOCK,
        "REF": dict(STOCK, scope="watch", origin="watchlist"),
        "TODAY": dict(STOCK, origin="tushare"),
        "OLD": dict(STOCK, scope="history", origin="archive"),
        "HK00001": dict(STOCK, market="hk"),
    }
    evaluate = research_selection.eligible_market
    calls = []

    def observe(cohort, history, market, day):
        assert set(history) == set(cohort) == {"ABC", "REF"} and market == "us"
        assert all(len(df) == 61 and df.index[-1] == day for df in history.values())
        calls.append(day)
        return evaluate(cohort, history, market, day)

    monkeypatch.setattr(research_selection, "eligible_market", observe)
    bars = dict.fromkeys([*pool, "SPY"], daily)
    result = replay_rotation(pool, bars, {"us": daily.index[70]})["us"]
    assert calls == [daily.index[60], daily.index[65]]
    assert result["catalog_count"] == 1
    for point in result["curve"]:
        assert point["codes"] == ["ABC"] and point["buckets"] == ["同业对照"]
        assert point["eligible"] == 1


@pytest.mark.parametrize("problem", ["absent", "duplicate", "invalid", "halt", "benchmark"])
def test_bad_price_invalidates_whole_pair_without_future_substitution(problem):
    daily = _bars()
    end = {"us": daily.index[65]}
    pool = {"ABC": STOCK, "DEF": STOCK}
    bars = dict.fromkeys([*pool, "SPY"], daily)
    point, = replay_rotation(pool, bars, end)["us"]["curve"]
    assert point["eligible"] == 2 and len(point["codes"]) == 1
    code = "SPY" if problem == "benchmark" else point["codes"][0]
    bad = daily.index[63]
    bars[code] = daily.copy()
    if problem in {"absent", "benchmark"}:
        bars[code] = daily.drop(bad)
    elif problem == "duplicate":
        bars[code] = pd.concat([daily, daily.loc[[bad]]])
    elif problem == "invalid":
        bars[code].loc[bad, "high"] = 1
    else:
        bars[code].loc[bad, "volume"] = 0
    result = replay_rotation(pool, bars, end)["us"]
    assert result["n"] == 0 and result["missing"] == 1 and result["status"] == "insufficient"
    assert result["strategy"] is result["random"] is result["matched"] is result["benchmark"] is None
    assert result["gaps"] == [dict(day=daily.index[60], reason="prices", codes=[code])]


def test_random_only_gap_is_counted_and_prior_returns_remain():
    daily = _bars()
    pool = {"ABC": STOCK, "DEF": STOCK}
    bars = dict.fromkeys([*pool, "SPY"], daily)
    end = {"us": daily.index[70]}
    first, second = replay_rotation(pool, bars, end)["us"]["curve"]
    random_only, = set(pool) - set(second["codes"])
    bars[random_only] = daily.drop(daily.index[69])
    result = replay_rotation(pool, bars, end)["us"]
    assert result["status"] == "partial" and result["n"] == result["missing"] == 1
    assert result["curve"] == [first] and result["gaps"][0]["codes"] == [random_only]


def test_uniform_sampling_is_repeatable_without_replacement_and_unstratified():
    daily = _bars()
    pool = dict.fromkeys("ABCDEF", STOCK)
    eligible = [{"code": code} for code in pool]
    weights = _uniform_weights(eligible, "us", daily.index[60])
    assert weights == _uniform_weights(reversed(eligible), "us", daily.index[60])
    assert sum(weights.values()) == 1 and max(weights.values()) <= .25
    assert len(weights) > 4
    result = replay_rotation(pool, dict.fromkeys([*pool, "SPY"], daily), {"us": daily.index[65]})["us"]
    assert result["random_idle"] == 0 and result["idle"] == 75
    assert result["random"] == result["benchmark"] == 9.8 and result["strategy"] == 2.45
    assert result["matched"] == result["strategy"]


def test_history_gap_differs_from_a_legitimate_all_cash_decision():
    daily = _bars()
    gap = _run(daily.drop(daily.index[15]), daily)
    assert gap["gaps"][0]["reason"] == "history" and gap["idle"] is None
    cash = _run(daily.assign(volume=1), daily)
    assert cash["n"] == 1 and cash["idle"] == cash["random_idle"] == 100
    assert cash["strategy"] == cash["random"] == 0 and cash["benchmark"] == 9.8


@pytest.mark.parametrize("pos,pending", [(59, 0), (60, 1), (64, 1)])
def test_short_or_pending_windows_cannot_earn_a_return(pos, pending):
    daily = _bars()
    result = _run(daily, daily, pos)
    assert result["status"] == "insufficient" and not result["curve"]
    assert result["n"] == result["missing"] == 0 and result["pending"] == pending
    assert result["strategy"] is result["idle"] is result["drawdown"] is None


def test_market_calendars_and_benchmarks_are_independent():
    pool, bars, dates = {}, {}, {}
    for market, code, benchmark in (("cn", "600000", "510300"), ("hk", "HK00700", "HK02800")):
        daily = _bars(market)
        pool[code] = dict(STOCK, market=market)
        bars[code] = bars[benchmark] = daily
        dates[market] = daily.index[65]
    results = replay_rotation(pool, bars, dates)
    assert results["cn"]["benchmark_code"] == "510300" and results["hk"]["benchmark_code"] == "HK02800"
    assert dates["cn"] != dates["hk"]
    for market, date in dates.items():
        assert results[market]["curve"][0]["day"] == date and results[market]["n"] == 1


@pytest.mark.parametrize("fee", [-1, 5000, True, float("nan")])
def test_invalid_costs_rejected(fee):
    with pytest.raises(ValueError, match="cost_bps"):
        replay_rotation({}, {}, {}, cost_bps=fee)
