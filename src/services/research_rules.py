"""Closed-bar technical events for the current watchlist and static catalog.

This is a present-day cohort study with overlapping windows, not a portfolio
simulation. The rotating discovery pool is scored only as of the cutoff.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math

import numpy as np
import pandas as pd

from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar
from src.services.research_market import BENCHMARK, FIELDS, normalize_bars
from src.stock_analyzer import StockTrendAnalyzer


HORIZONS = (1, 3, 5, 10, 20)
RULES = (
    "MA5/10放量金叉", "MA10/20金叉", "20日放量突破", "MA10缩量回踩",
    "MACD金叉", "RSI12超卖回升", "20日相对强度转正",
)


def _align(frame: pd.DataFrame | None, sessions: pd.Index) -> pd.DataFrame:
    """Missing, duplicate or invalid sessions stay gaps on the exchange axis."""
    if frame is None or frame.empty:
        return pd.DataFrame(index=sessions, columns=FIELDS, dtype=float)
    rows = frame.loc[frame.index.isin(sessions) & ~frame.index.duplicated(keep=False)]
    rows = rows.reindex(columns=FIELDS).rename_axis("date").reset_index()
    return normalize_bars(rows, sessions[-1]).reindex(sessions).astype(float)


def _cross(delta: pd.Series) -> pd.Series:
    return (delta.shift(1) <= 0) & (delta > 0)


def _triggers(frame: pd.DataFrame, benchmark: pd.Series) -> list[list[int]]:
    """Compute in chronological order, restarting recursive indicators after gaps."""
    hits = [[] for _ in RULES]
    valid = frame.close.notna().to_numpy()
    edges = np.flatnonzero(np.diff(np.r_[False, valid, False])).reshape(-1, 2)
    analyzer = StockTrendAnalyzer()
    for start, stop in edges:
        if stop - start < 11:
            continue
        df = analyzer._calculate_mas(frame.iloc[start:stop])
        df = analyzer._calculate_rsi(analyzer._calculate_macd(df))
        volume_ratio = df.volume / df.volume.shift(1).rolling(5).mean()
        heavy = volume_ratio >= analyzer.VOLUME_HEAVY_RATIO
        pullback = (
            (df.MA10 > df.MA20) & (df.close < df.close.shift(1))
            & (df.close >= df.MA10) & (df.close <= df.MA10 * (1 + analyzer.MA_SUPPORT_TOLERANCE))
            & (volume_ratio <= analyzer.VOLUME_SHRINK_RATIO)
        )
        rsi = df[f"RSI_{analyzer.RSI_MID}"]
        reference = benchmark.iloc[start:stop]
        strength = df.close / df.close.shift(20) - reference / reference.shift(20)
        # Two consecutive 20-session returns require 22 complete closes.
        relative = _cross(strength) & (reference.rolling(22).count() == 22)
        age = np.arange(1, len(df) + 1)
        masks = (
            _cross(df.MA5 - df.MA10) & heavy,
            _cross(df.MA10 - df.MA20),
            (df.close > df.high.shift(1).rolling(20).max()) & heavy,
            pullback,
            _cross(df.MACD_BAR) & (age >= analyzer.MACD_SLOW + analyzer.MACD_SIGNAL),
            _cross(rsi - analyzer.RSI_OVERSOLD) & (age >= analyzer.RSI_MID + 2),
            relative,
        )
        for positions, mask in zip(hits, masks):
            positions.extend((np.flatnonzero(mask) + start).tolist())
    return hits


def _returns(frame: pd.DataFrame) -> dict[int, np.ndarray]:
    """Index each open-to-close window by its exact exit session."""
    windows = {}
    for days in HORIZONS:
        gross = (frame.close / frame.open.shift(days - 1) - 1) * 100
        complete = frame.close.rolling(days).count() == days
        windows[days] = gross.where(complete).to_numpy()
    return windows


@dataclass
class _Summary:
    n: int = 0
    wins: int = 0
    total: float = 0.0
    worst: float | None = None
    excess_n: int = 0
    excess_total: float = 0.0
    pending: int = 0
    missing: int = 0

    def add(self, net: float, excess: float | None) -> None:
        self.n += 1
        self.wins += int(net > 0)
        self.total += net
        self.worst = net if self.worst is None else min(net, self.worst)
        if excess is not None:
            self.excess_n += 1
            self.excess_total += excess

    def as_dict(self) -> dict:
        return dict(
            n=self.n, win=round(100 * self.wins / self.n, 4) if self.n else None,
            mean=round(self.total / self.n, 6) if self.n else None,
            worst=round(self.worst, 6) if self.n else None,
            excess_n=self.excess_n,
            excess=round(self.excess_total / self.excess_n, 6) if self.excess_n else None,
            pending=self.pending, missing=self.missing,
        )


def evaluate_rules(pool, bars, dates, *, cost_bps=10) -> dict:
    """Measure close signals at the next session's open through horizon N's close.

    Net and excess are percentage points. Deduct a flat per-side cost twice,
    then compare against the same market ETF's gross return. An unavailable
    benchmark only removes the pair from excess statistics. A one-day window
    is a price observation even where same-day resale is restricted.
    """
    if isinstance(cost_bps, bool) or not math.isfinite(cost_bps) or not 0 <= cost_bps < 10000:
        raise ValueError("cost_bps must be finite and in [0, 10000)")
    summaries = defaultdict(_Summary)
    recent = defaultdict(list)
    current = {code: [] for code in pool}
    for market, index_code in BENCHMARK.items():
        codes = sorted(k for k, item in pool.items() if item["market"] == market)
        if not codes:
            continue
        end = dates[market]
        start = min(
            (bars[k].index.min() for k in codes if k in bars and not bars[k].empty),
            default=end,
        )
        calendar = get_exchange_calendar(MARKET_EXCHANGE[market])
        sessions = calendar.sessions_in_range(min(start, end), end).strftime("%Y-%m-%d")
        if sessions.empty:
            continue
        benchmark = _align(bars.get(index_code), sessions)
        reference = _returns(benchmark)
        benchmark_basis = benchmark.attrs.get("price_basis")
        for code in codes:
            item = pool[code]
            historical = item["scope"] == "watch" or item.get("origin") == "catalog"
            frame = _align(bars.get(code), sessions)
            basis = frame.attrs.get("price_basis")
            comparable = basis == benchmark_basis
            ref_close = benchmark.close if comparable else pd.Series(index=sessions, dtype=float)
            hits = _triggers(frame, ref_close)
            current[code] = [
                rule for rule, positions in zip(RULES, hits)
                if positions and sessions[positions[-1]] == end
            ]
            if not historical:
                continue
            scope = item["scope"]
            windows = _returns(frame)
            for rule, positions in zip(RULES, hits):
                for days in HORIZONS:
                    # Bound each dashboard slice separately so short horizons
                    # cannot evict the latest examples of longer horizons.
                    key = market, scope, rule, days
                    stats = summaries[key]
                    group = recent[key]
                    for pos in positions:
                        exit_pos = pos + days
                        if exit_pos >= len(sessions):
                            stats.pending += 1
                            continue
                        raw = float(windows[days][exit_pos])
                        if not math.isfinite(raw):
                            stats.missing += 1
                            continue
                        # Do not count a floating-point residue at breakeven as a win.
                        net = round(raw - 2 * cost_bps / 100, 10)
                        ref = float(reference[days][exit_pos])
                        excess = net - ref if (days == 1 or comparable) and math.isfinite(ref) else None
                        stats.add(net, excess)
                        group.append(dict(
                            code=code, market=market, scope=scope, rule=rule, day=sessions[pos],
                            days=days, entry_day=sessions[pos + 1], exit_day=sessions[exit_pos],
                            net=round(net, 6), excess=round(excess, 6) if excess is not None else None,
                            basis=basis,
                        ))
                        if len(group) > 10:
                            group.sort(key=lambda x: (x["day"], x["exit_day"], x["code"]), reverse=True)
                            group.pop()

    stats = [
        dict(market=market, scope=scope, rule=rule, days=days, **value.as_dict())
        for (market, scope, rule, days), value in summaries.items()
    ]
    events = sorted(
        (row for group in recent.values() for row in group),
        key=lambda x: (x["day"], x["exit_day"], x["code"]), reverse=True,
    )
    return {"stats": stats, "current": current, "events": events}
