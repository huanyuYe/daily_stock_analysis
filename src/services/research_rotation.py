"""Non-overlapping, exchange-local replays of the discovery allocation.

The cohort is the current static catalog. Today's watchlist conditions the
draws but cannot be traded. This introduces survivorship and membership bias.
No result here reconstructs historical membership of an investable index.
"""

from __future__ import annotations

from collections import Counter
import math
import random

import numpy as np

from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar
from src.services.research_market import BENCHMARK
from src.services.research_rules import _align


_SLOTS = 4
_DRAWS = 32
_LOOKBACK = 61
_HOLD = 5
_LINES = ("strategy", "random", "matched", "benchmark")


def _uniform_weights(eligible, market, day):
    """Average 32 independent equal-slot baskets before compounding each period."""
    codes = sorted({row["code"] for row in eligible})
    rng = random.Random(f"uniform|{market}|{day}")
    counts = Counter()
    for _ in range(_DRAWS):
        counts.update(rng.sample(codes, min(len(codes), _SLOTS)))
    return {code: count / (_SLOTS * _DRAWS) for code, count in counts.items()}


def _paths(frames, start, portfolios, cost_bps):
    """Mark fixed quantities daily from the next open, keeping unused slots in cash."""
    paths = {}
    missing = []
    for code in sorted(set().union(*portfolios)):
        holding = frames[code].iloc[start:start + _HOLD]
        # Alignment already rejected inconsistent OHLC, zero volume and duplicates.
        if holding.close.isna().any():
            missing.append(code)
            continue
        change = holding.close.to_numpy() / holding.open.iloc[0] - 1
        change -= cost_bps / 10000
        change[-1] -= cost_bps / 10000
        paths[code] = change
    if missing:
        return None, missing
    values = np.ones((len(portfolios), _HOLD))
    for row, weights in zip(values, portfolios):
        for code, weight in weights.items():
            row += weight * paths[code]
    if not np.isfinite(values).all() or (values < 0).any():
        raise ValueError("Rotation prices or costs imply invalid portfolio value")
    return values, []


def _replay_market(pool, bars, market, end, cost_bps, anchor):
    from src.services.research_selection import draw, eligible_market

    catalog = {
        code for code, item in pool.items()
        if item["market"] == market and item["scope"] == "pool" and item.get("origin") == "catalog"
    }
    cohort = {
        code: pool[code] for code in sorted(pool)
        if code in catalog or (pool[code]["market"] == market and pool[code]["scope"] == "watch")
    }
    benchmark = BENCHMARK[market]
    result = dict(
        market=market, benchmark_code=benchmark, catalog_count=len(catalog),
        status="insufficient", draws=_DRAWS, n=0, missing=0, pending=0,
        idle=None, random_idle=None, strategy=None, random=None, matched=None, benchmark=None,
        drawdown=None, random_drawdown=None, matched_drawdown=None, benchmark_drawdown=None,
        mixed_basis=False, curve=[], gaps=[],
        sample="固定使用当前目录和当前观察名单，有成分与幸存者偏差。仅在配对完整的窗口复利。",
    )
    first = min(
        (bars[k].index.min() for k in catalog if k in bars and not bars[k].empty),
        default=end,
    )
    calendar = get_exchange_calendar(MARKET_EXCHANGE[market])
    sessions = calendar.sessions_in_range(min(first, end), end).strftime("%Y-%m-%d")
    if len(sessions) < _LOOKBACK:
        return result

    start = _LOOKBACK - 1
    if anchor is not None:
        if not calendar.is_session(anchor):
            raise ValueError(f"Rotation anchor must be a trading session for {market}")
        if anchor > end:
            return result
        if anchor >= sessions[start]:
            start = sessions.get_loc(anchor)
        else:
            # A rolling provider history may lose any number of leading sessions.
            # Keep the original cadence across holidays and incomplete windows.
            elapsed = len(calendar.sessions_in_range(anchor, sessions[start])) - 1
            start += -elapsed % _HOLD

    frames = {k: _align(bars.get(k), sessions) for k in set(cohort) | {benchmark}}
    wealth = np.ones(len(_LINES))
    peaks = np.ones(len(_LINES))
    drawdowns = np.zeros(len(_LINES))
    for pos in range(start, len(sessions), _HOLD):
        day = sessions[pos]
        if pos + _HOLD >= len(sessions):
            result["pending"] += 1
            break
        # The selector receives only the lookback available at this close.
        past = {k: frames[k].iloc[pos + 1 - _LOOKBACK:pos + 1] for k in cohort}
        if not any(past[k].close.notna().all() for k in catalog):
            result["gaps"].append(dict(day=day, reason="history", codes=[]))
            continue
        eligible = eligible_market(cohort, past, market, day)
        picks = draw(cohort, eligible, market, day)
        codes = [row["code"] for row in picks]
        eligible_codes = {r["code"] for r in eligible}
        if (len(codes) > _SLOTS or len(codes) != len(set(codes))
                or not set(codes) <= eligible_codes <= catalog):
            raise ValueError("Rotation selector returned an invalid basket")
        strategy = dict.fromkeys(codes, 1 / _SLOTS)
        uniform = _uniform_weights(eligible, market, day)
        # Reuse the same draws and costs, scaling invested capital before compounding.
        ratio = sum(strategy.values()) / sum(uniform.values()) if uniform else 0
        matched = {code: weight * ratio for code, weight in uniform.items()}
        portfolios = (strategy, uniform, matched, {benchmark: 1.0})
        paths, missing = _paths(frames, pos + 1, portfolios, cost_bps)
        if missing:
            # No replacement, shrinking of the holding period or selective
            # omission of random draws after seeing future prices.
            result["gaps"].append(dict(day=day, reason="prices", codes=missing))
            continue
        bases = {frames[k].attrs.get("price_basis") for k in set().union(*portfolios)}
        result["mixed_basis"] |= len(bases) > 1
        daily = wealth[:, None] * paths
        high = np.maximum.accumulate(np.column_stack((peaks, daily)), axis=1)[:, 1:]
        drawdowns = np.minimum(drawdowns, (daily / high - 1).min(axis=1))
        peaks = high[:, -1]
        wealth = daily[:, -1]
        result["curve"].append(dict(
            day=sessions[pos + _HOLD], signal_day=day, entry_day=sessions[pos + 1],
            codes=codes, buckets=[p["bucket"] for p in picks], eligible=len(eligible_codes),
            idle=(1 - sum(strategy.values())) * 100, random_idle=(1 - sum(uniform.values())) * 100,
            **{key: round(float((v - 1) * 100), 6) for key, v in zip(_LINES, wealth)},
        ))

    curve = result["curve"]
    result.update(n=len(curve), missing=len(result["gaps"]))
    if curve:
        result["status"] = "partial" if result["missing"] else "ok"
        for key in _LINES:
            result[key] = curve[-1][key]
        for key in ("idle", "random_idle"):
            result[key] = round(sum(row[key] for row in curve) / len(curve), 4)
        for key, value in zip(("drawdown", "random_drawdown", "matched_drawdown", "benchmark_drawdown"), drawdowns):
            result[key] = round(float(value * 100), 6)
    return result


def replay_rotation(pool, bars, dates, *, cost_bps=10, anchors=None) -> dict:
    """Return per-market net percentages, with each window fully entered and exited.

    Four slots receive 25% each. The matched line holds the same cash fraction
    as the strategy, using the uniform basket for the balance. The ETF is fully
    invested. All pay the same flat fee on each side. Maximum drawdown uses
    daily closes within each five-session window. Gaps do not earn returns.
    Optional market-to-ISO-session anchors fix the first signal and its cadence.
    """
    if isinstance(cost_bps, bool) or not math.isfinite(cost_bps) or not 0 <= cost_bps < 5000:
        raise ValueError("cost_bps must be finite and in [0, 5000)")
    return {
        market: _replay_market(pool, bars, market, dates[market], cost_bps, (anchors or {}).get(market))
        for market in BENCHMARK if market in dates
    }
