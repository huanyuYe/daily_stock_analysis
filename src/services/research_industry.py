"""Dated Baostock industry membership for the CN discovery universe."""

from __future__ import annotations

from contextlib import redirect_stdout
from datetime import date, datetime, timedelta
from io import StringIO
import json
import logging
from pathlib import Path
import subprocess
import sys
from zoneinfo import ZoneInfo

import pandas as pd


logger = logging.getLogger(__name__)
_FIELDS = {
    "sectors": ("updateDate", "code", "code_name", "industry", "industryClassification"),
    "basic": ("code", "code_name", "ipoDate", "outDate", "type", "status"),
}
_COLUMNS = ["ts_code", "name", "industry", "list_date"]
_SHANGHAI = ZoneInfo("Asia/Shanghai")
# A weekly industry snapshot is usable until its next weekly refresh.
_MAX_AGE = timedelta(days=7)


def _rows(result, kind: str, columns=None) -> pd.DataFrame:
    """Read all SDK pages without ResultData.get_data's removed pandas append."""
    columns = columns or _FIELDS[kind]
    records = []
    while result.error_code == "0" and result.next():
        records.append(result.get_row_data())
    # On a failed socket read, ResultData.next() can return False without
    # changing error_code or clearing the previous full page. A normal terminal
    # page is short, or empty when the count is an exact multiple of page size.
    last_page = getattr(result, "data", None)
    if last_page and str(len(last_page)) == str(getattr(result, "per_page_count", None)):
        raise ValueError(f"Baostock {kind} stopped on a full page")
    if result.error_code != "0" or not records or not set(columns).issubset(result.fields):
        raise ValueError(f"Baostock {kind} returned no complete data")
    return pd.DataFrame(records, columns=result.fields)[list(columns)]


def _download(day: str, kinds: list[str]) -> dict[str, str]:
    # One full-market cursor can take a minute. Allow 90 seconds per directory
    # requested, keeping a hard wall-clock limit on SDK login and paging.
    result = subprocess.run(
        [sys.executable, "-m", __name__, day, *kinds],
        cwd=Path(__file__).resolve().parents[2],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=90 * len(kinds),
    )
    return json.loads(result.stdout)


def _read_csv(source, kind: str, day: date) -> pd.DataFrame:
    frame = pd.read_csv(source, dtype=str, keep_default_na=False, encoding="utf-8-sig",
                        usecols=list(_FIELDS[kind]))
    if kind == "sectors":
        dates = pd.to_datetime(frame["updateDate"], format="%Y-%m-%d", errors="coerce")
        latest = dates[dates <= pd.Timestamp(day)].max()
        if pd.isna(latest) or day - latest.date() >= _MAX_AGE:
            raise ValueError("Missing or stale industry snapshot")
        frame = frame.loc[dates == latest].copy()
    if frame.empty or frame["code"].duplicated().any():
        raise ValueError(f"Empty or duplicate Baostock {kind} rows")
    return frame


def _combine(sectors: pd.DataFrame, basic: pd.DataFrame, day: date) -> pd.DataFrame:
    # query_stock_basic is undated. Use only stable issuance facts, never
    # today's security name or active-list flag to select historical members.
    listing = basic.loc[basic["type"] == "1", ["code", "ipoDate", "outDate"]]
    rows = sectors.merge(listing, on="code", validate="one_to_one")
    ipo = pd.to_datetime(rows["ipoDate"], format="%Y-%m-%d", errors="coerce")
    end = pd.to_datetime(rows["outDate"], format="%Y-%m-%d", errors="coerce")
    code = rows["code"].str.lower().str.extract(r"^(sh|sz)\.([0-9]{6})$")
    rows["ts_code"] = code[1] + "." + code[0].str.upper()
    rows["list_date"] = ipo.dt.strftime("%Y%m%d")
    rows["name"] = rows["code_name"].str.strip()
    rows["industry"] = rows["industry"].str.strip().str.replace(r"^[A-Z][0-9]{2}", "", regex=True).str.strip()
    keep = (
        (ipo <= pd.Timestamp(day))
        & ((rows["outDate"] == "") | (end > pd.Timestamp(day)))
        & rows["ts_code"].notna() & rows["name"].ne("") & rows["industry"].ne("")
    )
    output = rows.loc[keep, _COLUMNS].reset_index(drop=True)
    output.attrs["industry_date"] = sectors["updateDate"].iloc[0]
    output.attrs["industry_source"] = "baostock"
    return output


def fallback_basics(day: str, cache: Path, *, offline: bool = False) -> pd.DataFrame:
    """Return a Tushare-shaped listing table or an empty frame on provider failure.

    The caller must still inner-join the exact trade day's liquid securities.
    Only the dated sector file contributes the security names and classification.
    """
    target = date.fromisoformat(day)
    if target > datetime.now(_SHANGHAI).date():
        raise ValueError("Industry snapshot day is in the future")
    files = {kind: cache / f"cn-{kind}.csv" for kind in _FIELDS}
    tables = {}
    missing = []
    for kind, path in files.items():
        try:
            if kind == "basic":
                fetched = datetime.fromtimestamp(path.stat().st_mtime, _SHANGHAI).date()
                if target - fetched >= _MAX_AGE:
                    raise ValueError("Expired listing cache")
            tables[kind] = _read_csv(path, kind, target)
        except (OSError, ValueError):
            missing.append(kind)

    if missing:
        if offline:
            return pd.DataFrame(columns=_COLUMNS)
        try:
            csvs = _download(target.isoformat(), missing)
            for kind in missing:
                tables[kind] = _read_csv(StringIO(csvs[kind]), kind, target)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as exc:
            logger.warning("Baostock industry refresh unavailable (%s)", type(exc).__name__)
            return pd.DataFrame(columns=_COLUMNS)
    result = _combine(tables["sectors"], tables["basic"], target)
    if missing and not result.empty:
        from src.services.research_market import write_atomic

        for kind in missing:
            write_atomic(files[kind], tables[kind].to_csv(index=False))
    return result


if __name__ == "__main__":
    from data_provider.baostock_fetcher import BaostockFetcher

    payload = {}
    with redirect_stdout(sys.stderr), BaostockFetcher()._baostock_session() as bs:
        for requested in sys.argv[2:]:
            query = bs.query_stock_industry(date=sys.argv[1]) if requested == "sectors" else bs.query_stock_basic()
            payload[requested] = _rows(query, requested).to_csv(index=False)
    print(json.dumps(payload))
