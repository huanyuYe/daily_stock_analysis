"""Exercise the actual stratified selector on synthetic exchange sessions."""

import numpy as np
import pandas as pd
import pytest

from src.core.trading_calendar import get_exchange_calendar
from src.services.research_selection import BUCKETS, discover, draw, eligible_market, select_market


DAY = "2026-11-25"


def _item(sector, kind="stock", scope="pool", market="us"):
    return dict(name=sector, kind=kind, scope=scope, market=market, sector=sector)


def _frame(scale=1):
    days = get_exchange_calendar("XNYS").sessions_window(DAY, -61).strftime("%Y-%m-%d")
    returns = np.resize([.012, -.01, .004], len(days))
    close = 100 * np.cumprod(1 + scale * returns)
    return pd.DataFrame(dict(close=close, volume=1e6), index=days)


def _example():
    pool = {code: _item("通信", scope="watch") for code in ("REF", "A", "B")}
    pool.update(PEER=_item("通信"), INV=_item("能源"), ETF=_item("宽基", "etf"), ALT=_item("消费"),
                OLD=_item("历史", scope="history"), FOLLOW=_item("医疗", scope="follow"),
                FOREIGN=_item("通信", market="hk"))
    bars = dict.fromkeys(pool, _frame())
    bars["INV"] = _frame(-1)
    return pool, bars


def test_all_four_buckets_real_correlations_and_no_monitor_members():
    pool, bars = _example()
    picks, counts = discover(pool, bars, {"us": DAY})
    assert counts == {"us": 4}
    assert [x["code"] for x in picks] == ["PEER", "INV", "ETF", "ALT"]
    assert tuple(x["bucket"] for x in picks) == BUCKETS
    assert picks[1]["beta"] == picks[1]["corr"] == -1 and picks[1]["references"] == 3
    assert all(x["day"] == DAY and x["reason"] for x in picks)
    assert picks == select_market(pool, bars, "us", DAY, DAY)


def test_incomplete_watch_reference_leaves_low_correlation_slot_unfilled():
    pool, bars = _example()
    bars["A"] = bars["A"].iloc[1:]
    picks = select_market(pool, bars, "us", DAY, DAY)
    assert [p["bucket"] for p in picks] == ["同业对照", "基金观察", "跨行业探索"]
    assert all(p["references"] == 2 and p["corr"] is p["beta"] is None for p in picks)


def test_candidate_screen_uses_current_sessions_only_and_respects_instrument_turnover():
    normal = _frame()
    normal.loc["2026-11-27"] = [1., 0.]  # Known only after the cutoff.
    thin = normal.assign(volume=20000.)
    interrupted = normal.drop(normal.index[10])
    huge = normal.copy()
    huge.iloc[10, 0] *= 2
    bad = normal.copy()
    bad.iloc[20, 1] = 0
    bars = dict(OK=normal, THIN=thin, FUND=thin, GAP=interrupted, JUMP=huge, HALT=bad,
                FLAT=normal.assign(close=100.), VOL=_frame(12), DUP=pd.concat([normal, normal.iloc[:1]]))
    pool = {k: _item("消费", "fund" if k == "FUND" else "stock") for k in bars}
    rows = eligible_market(pool, bars, "us", DAY)
    assert [r["code"] for r in rows] == ["FUND", "OK"]
    assert rows[1]["price"] == round(normal.loc[DAY, "close"], 4)
    assert eligible_market(pool, bars, "us", "2026-11-26") == []  # Thanksgiving.


@pytest.mark.parametrize("corr,beta", [(0.31, 0.1), (0.1, 0.51)])
def test_correlation_and_beta_are_independent_filters(corr, beta):
    pool, bars = _example()
    rows = eligible_market(pool, bars, "us", DAY)
    for r in rows:
        if r["code"] == "INV":
            r.update(corr=corr, beta=beta)
    assert "低相关" not in {x["bucket"] for x in draw(pool, rows, "us", DAY)}


def test_seeded_draw_is_order_invariant_and_never_backfills_unknown_sectors():
    pool = {str(i): _item("消费") for i in range(10)}
    pool.update(UNKNOWN=_item("未分类"), FUND=_item("黄金", "fund"))
    rows = eligible_market(pool, dict.fromkeys(pool, _frame()), "us", DAY)
    original = draw(pool, rows, "us", DAY)
    assert original == draw(pool, rows[::-1], "us", DAY)
    assert len({p["code"] for p in original}) == 2
    assert {p["sector"] for p in original} == {"消费", "黄金"}
    assert len({draw(pool, rows, "us", str(i))[-1]["code"] for i in range(15)}) > 1
