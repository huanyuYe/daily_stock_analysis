"""Deterministic, stratified candidate discovery separate from portfolio actions."""

from __future__ import annotations

from collections import Counter
from functools import lru_cache
import math

import numpy as np

from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar
from src.services.research_market import stable_key

BUCKETS = ("同业对照", "低相关", "基金观察", "跨行业探索")
# Each market gets one research slot per bucket. A vacant slot stays vacant.
_MIN_TURNOVER = {"cn": 10_000_000, "hk": 5_000_000, "us": 5_000_000}


@lru_cache(maxsize=512)
def _window(market, day):
    cal = get_exchange_calendar(MARKET_EXCHANGE[market])
    if not cal.is_session(day):
        return ()
    return tuple(x.date().isoformat() for x in cal.sessions_window(day, -61))


def _series(df, sessions):
    if df is None or not sessions or len(df) < len(sessions) or df.index.has_duplicates:
        return None
    frame = df.reindex(sessions)
    prices = frame.close.to_numpy(dtype=float)
    volumes = frame.volume.to_numpy(dtype=float)
    if not (np.isfinite(prices).all() and (prices > 0).all()
            and np.isfinite(volumes).all() and (volumes > 0).all()):
        return None
    return prices, volumes, prices[1:] / prices[:-1] - 1


def eligible_market(pool, bars, market, day):
    """Use only sessions available by this close. Exclude thin or interrupted series."""
    sessions = _window(market, day)
    watched = []
    for code, item in pool.items():
        if item["market"] != market or item["scope"] != "watch":
            continue
        data = _series(bars.get(code), sessions)
        if data is not None:
            watched.append(data[2])
    reference = np.mean(watched, axis=0) if len(watched) >= 3 else None
    rows = []
    for code, item in sorted(pool.items()):
        if item["market"] != market or item["scope"] != "pool":
            continue
        data = _series(bars.get(code), sessions)
        if data is None:
            continue
        price, volume, returns = data
        turnover = float(np.median(price[-20:] * volume[-20:]))
        floor = _MIN_TURNOVER[market] if item["kind"] == "stock" else 1_000_000
        vol = float(np.std(returns[-20:], ddof=1))
        if turnover < floor or not 0 < vol <= 0.08 or np.max(np.abs(returns)) > 0.35:
            continue
        corr, beta = None, None
        if reference is not None and np.std(reference) > 1e-8:
            corr = round(float(np.corrcoef(reference, returns)[0, 1]), 4)
            beta = round(float(np.cov(returns, reference)[0, 1] / np.var(reference, ddof=1)), 4)
        rows.append(dict(
            code=code, market=market, kind=item["kind"], sector=item["sector"], name=item["name"],
            day=day, price=round(float(price[-1]), 4), corr=corr, beta=beta,
            change=round(float(price[-1] / price[-21] - 1) * 100, 2),
            volatility=round(vol * 100, 3), turnover=round(turnover), references=len(watched),
        ))
    return rows


def select_market(pool, bars, market, day, seed):
    return draw(pool, eligible_market(pool, bars, market, day), market, seed)


def draw(pool, eligible, market, seed):
    """Weighted sampling without replacement; the seed determines every selection."""
    existing = Counter(
        r["sector"] for r in pool.values()
        if r["market"] == market and r["scope"] == "watch" and r["sector"] != "未分类"
    )
    picked, sectors = [], Counter()
    # Fill the strictest constraints first. Do not dilute a category to fill its quota.
    for bucket in BUCKETS:
        choices = []
        for row in eligible:
            code, sector = row["code"], row["sector"]
            if any(x["code"] == code for x in picked) or sector == "未分类" or sectors[sector] >= 2:
                continue
            if bucket == "同业对照":
                if not existing[sector] or row["kind"] != "stock":
                    continue
                weight = math.sqrt(existing[sector]) / (1 + row["volatility"])
                reason = f"本市场已有 {existing[sector]} 只同业，比较行业内的替代标的"
            elif bucket == "低相关":
                if (row["corr"] is None or row["corr"] > 0.30 or row["beta"] > 0.50
                        or existing[sector] or sectors[sector]):
                    continue
                weight = (1.1 - row["corr"]) / (1 + row["volatility"])
                reason = f"与本市场 {row['references']} 只观察标的等权日收益做 60 日比较"
            elif bucket == "基金观察":
                if row["kind"] not in {"etf", "fund"} or sectors[sector]:
                    continue
                weight = (2 if row["kind"] == "fund" else 1) / (1 + existing[sector])
                reason = "对照基金与单一股票的不同表现，优先低覆盖类别"
            else:
                if existing[sector] or sectors[sector] or row["kind"] != "stock":
                    continue
                weight = min(2.0, max(0.5, 1 + row["change"] / 40)) / (1 + row["volatility"])
                reason = "观察名单尚未覆盖的行业，按动量和波动加权抽样"
            key = -math.log(stable_key(f"{seed}|{market}|{bucket}", code)) / weight
            choices.append((key, code, {**row, "bucket": bucket, "reason": reason}))
        if choices:
            chosen = min(choices)[2]
            picked.append(chosen)
            sectors[chosen["sector"]] += 1
    return picked


def discover(pool, bars, dates):
    picks = []
    counts = {}
    for market, day in dates.items():
        eligible = eligible_market(pool, bars, market, day)
        counts[market] = len(eligible)
        picks.extend(draw(pool, eligible, market, day))
    return picks, counts
