"""Temporary XSHG extension for exchange-calendars releases ending in 2026."""

from functools import lru_cache

import pandas as pd
from exchange_calendars.exchange_calendar_xshg import XSHGExchangeCalendar


# 上证函〔2026〕4229号, published 2026-12-23. Weekend make-up workdays
# remain non-trading days under the exchange's regular weekday mask.
# https://www.sse.com.cn/disclosure/announcement/general/c/c_20261223_10841920.shtml
_SSE_2027_CLOSURES = pd.DatetimeIndex([
    "2027-01-01",
    "2027-02-05", "2027-02-08", "2027-02-09", "2027-02-10", "2027-02-11", "2027-02-12",
    "2027-04-05",
    "2027-05-03", "2027-05-04", "2027-05-05",
    "2027-06-09",
    "2027-09-15",
    "2027-10-01", "2027-10-04", "2027-10-05", "2027-10-06", "2027-10-07",
])


class _XSHGThrough2027(XSHGExchangeCalendar):
    @classmethod
    def precomputed_holidays(cls):
        return super().precomputed_holidays().union(_SSE_2027_CLOSURES)


@lru_cache(maxsize=1)
def xshg_through_2027() -> XSHGExchangeCalendar:
    """Preserve the native session hours, breaks, and previous holiday history."""
    return _XSHGThrough2027(end="2027-12-31")
