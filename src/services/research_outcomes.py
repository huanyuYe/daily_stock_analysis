"""Exchange-session event study of scheduled recommendations.

All returns are percentages. Price changes are independent observations, not
a portfolio equity curve. Reductions and exits measure avoided price changes
relative to continuing to hold. A recorded quote is only a reference price.
"""

from __future__ import annotations

from datetime import date, datetime
from functools import lru_cache
import math
from typing import NamedTuple

import exchange_calendars as xcals
import pandas as pd

from src.core.backtest_engine import BacktestEngine, EvaluationConfig
from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar, get_market_now
from src.services.decision_signal_outcome_service import SUPPORTED_OUTCOME_HORIZONS
from src.services.research_market import BENCHMARK


class _Bar(NamedTuple):
    date: date
    open: float | None
    high: float
    low: float
    close: float


def action_window(market: str, published: datetime, horizon: str) -> tuple[str, tuple[str, ...]]:
    """Use the first strictly future open, or a same-session reference quote."""
    day = published.date()
    calendar = get_exchange_calendar(MARKET_EXCHANGE[market])
    if horizon == "intraday":
        if not calendar.is_session(day):
            return "closed", ()
        if published >= calendar.session_close(day):
            return "late", ()
        basis = "open" if published < calendar.session_open(day) else "reference"
        return basis, (day.isoformat(),)

    count = SUPPORTED_OUTCOME_HORIZONS.get(horizon)
    if count is None:
        return "unsupported", ()
    start = calendar.date_to_session(day, direction="next")
    if calendar.session_open(start) <= published:
        start = calendar.next_session(start)
    sessions = calendar.sessions_window(start, count)
    return "open", tuple(session.date().isoformat() for session in sessions)


def _positive(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return number if math.isfinite(number) and number > 0 else None


def _bar(frame: pd.DataFrame | None, day: str, reference: bool) -> _Bar | None:
    if frame is None or day not in frame.index:
        return None
    row = frame.loc[day]
    # Never skip a halt or duplicate date by extending the holding period.
    if not isinstance(row, pd.Series) or not _positive(row.get("volume")):
        return None
    prefix = "raw_" if reference else ""
    high, low, close = (_positive(row.get(prefix + field)) for field in ("high", "low", "close"))
    if not high or not low or not close or not low <= close <= high:
        return None
    # No unadjusted open is needed for a quote-to-close observation.
    opening = None if reference else _positive(row.get("open"))
    if not reference and (not opening or not low <= opening <= high):
        return None
    return _Bar(date.fromisoformat(day), opening, high, low, close)


def evaluate_actions(signals, bars, dates, *, cost_bps=10) -> list[dict]:
    """Evaluate one record per event, through each market's latest closed day.

    The one-action cost is in basis points. Buy/add effects are raw returns less
    that cost. Sell/reduce effects are avoided declines less the same cost.
    Passive signals have no trade effect. Excess is the stock price change
    minus the same-window ETF return, regardless of action. Intraday reference
    prices have no comparable ETF entry quote. Overnight comparisons also
    require matching adjustment conventions.
    """
    if isinstance(cost_bps, bool) or not math.isfinite(cost_bps) or not 0 <= cost_bps < 10000:
        raise ValueError("cost_bps must be finite and in [0, 10000)")
    cost_pct = cost_bps / 100
    window = lru_cache(maxsize=4096)(action_window)

    @lru_cache(maxsize=32768)
    def daily(code, day, reference=False):
        return _bar(bars.get(code), day, reference)

    rows = []
    for signal in signals:
        row = {key: signal.get(key) for key in ("market", "code", "phase", "action", "score", "horizon")}
        row.update(day=None, status="invalid", basis=None, entry_day=None, exit_day=None,
                   raw=None, effect=None, excess=None)
        rows.append(row)
        market, code, action = row["market"], row["code"], row["action"]
        if market not in BENCHMARK or not code:
            continue
        try:
            stamp = datetime.fromisoformat(signal.get("as_of"))
        except (TypeError, ValueError):
            continue
        if stamp.utcoffset() is None:
            continue
        published = get_market_now(market, current_time=stamp)
        row["day"] = published.date().isoformat()
        try:
            cutoff = date.fromisoformat(dates.get(market))
            basis, sessions = window(market, published, row["horizon"])
        except (ValueError, TypeError, RuntimeError, xcals.errors.InvalidCalendarName):
            # Guessing weekdays would silently change event windows on holidays.
            row["status"] = "calendar"
            continue
        if not sessions:
            row["status"] = basis
            continue
        row.update(basis=basis, entry_day=sessions[0], exit_day=sessions[-1])
        if sessions[-1] > cutoff.isoformat():
            row["status"] = "pending"
            continue

        row["status"] = "missing"
        reference = basis == "reference"
        prices = [daily(code, day, reference) for day in sessions]
        if None in prices:
            continue
        start = _positive(signal.get("anchor_price")) if reference else prices[0].open
        if not start or not prices[0].low <= start <= prices[0].high:
            continue

        sign = {"buy": 1, "add": 1, "sell": -1, "reduce": -1}.get(action)
        result = BacktestEngine.evaluate_decision_signal(
            direction_expected={1: "up", -1: "not_up"}.get(sign, "not_down" if action == "hold" else "flat"),
            anchor_date=published.date(),
            start_price=start,
            forward_bars=prices,
            config=EvaluationConfig(eval_window_days=len(sessions)),
        )
        raw = result.get("stock_return_pct")
        if raw is None or not math.isfinite(raw):
            continue
        row.update(status="ok", raw=round(raw, 6))
        if sign is not None:
            row["effect"] = round(sign * raw - cost_pct, 6)
        benchmark_code = BENCHMARK[market]
        if not reference and benchmark_code in bars:
            basis_matches = bars[code].attrs.get("price_basis") == bars[benchmark_code].attrs.get("price_basis")
            if len(sessions) > 1 and not basis_matches:
                continue
            benchmark = [daily(benchmark_code, day) for day in sessions]
            if None not in benchmark:
                change = (benchmark[-1].close / benchmark[0].open - 1) * 100
                if math.isfinite(change):
                    row["excess"] = round(raw - change, 6)
    return rows
