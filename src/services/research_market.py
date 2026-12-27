"""Private, point-in-time research inputs. Never extend the trading watchlist."""

from __future__ import annotations

import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

import pandas as pd

from data_provider.tencent_fetcher import TencentFetcher
from data_provider.longbridge_cli import LongbridgeDailyCLI
from src.core.trading_calendar import MARKET_EXCHANGE, get_exchange_calendar, get_market_for_stock

BENCHMARK = {"cn": "510300", "hk": "HK02800", "us": "SPY"}
FIELDS = ["open", "high", "low", "close", "volume"]
_RAW_FIELDS = ["raw_high", "raw_low", "raw_close"]
_WARMUP = 61  # 60 session returns
logger = logging.getLogger(__name__)


def write_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".pending-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def stable_key(seed: str, code: str) -> float:
    # Independent of Python hash randomization, input ordering and worker count.
    raw = hashlib.sha256(f"{seed}|{code}".encode()).digest()
    return (int.from_bytes(raw[:6], "big") + 1) / (2**48 + 1)


def valid_code(code: str, market: str) -> bool:
    patterns = {"cn": r"[0-9]{6}", "hk": r"HK[0-9]{5}", "us": r"[A-Z][A-Z0-9.-]{0,10}"}
    return market in patterns and bool(re.fullmatch(patterns[market], code))


def cn_snapshot(day: str, cache: Path) -> dict:
    """Two bulk calls, no per-symbol fundamentals, no last-known universe substitution."""
    from data_provider.tushare_fetcher import TushareFetcher
    from src.services.research_industry import fallback_basics

    client = TushareFetcher()
    quote_path = cache / "cn-day.csv"
    quotes = pd.read_csv(quote_path, dtype={"trade_date": str}) if quote_path.exists() else pd.DataFrame()
    stamp = day.replace("-", "")
    if quotes.empty or set(quotes.trade_date) != {stamp}:
        quotes = client._call_api_with_rate_limit(
            "daily", trade_date=stamp, fields="ts_code,trade_date,amount,close"
        )
        if quotes.empty or set(quotes.trade_date.astype(str)) != {stamp}:
            raise ValueError("No market-wide snapshot for the expected session")
        write_atomic(quote_path, quotes.to_csv(index=False))
    try:
        basics = client._call_api_with_rate_limit(
            "stock_basic", list_status="L", fields="ts_code,name,industry,list_date"
        )
        if basics.empty:
            raise ValueError("Empty industry directory")
    except Exception as exc:
        logger.warning("Industry lookup fallback (%s)", type(exc).__name__)
        basics = fallback_basics(day, cache)
    return {"day": day, "rows": eligible_cn(basics, quotes, day),
            "source": basics.attrs.get("industry_source", "tushare"),
            "industry_date": basics.attrs.get("industry_date", day)}


def eligible_cn(basics, quotes, day):
    if quotes.empty or basics.empty:
        return []
    cutoff = (date.fromisoformat(day) - timedelta(days=180)).strftime("%Y%m%d")
    result = []
    for row in basics.merge(quotes, on="ts_code", validate="one_to_one").dropna().itertuples():
        code = row.ts_code.split(".")[0]
        if (str(row.trade_date) != day.replace("-", "") or not valid_code(code, "cn")
                or not code.startswith(("00", "30", "60", "68"))
                or str(row.list_date) > cutoff or not str(row.industry).strip()
                or any(x in row.name.upper() for x in ("ST", "退"))
                or row.close <= 0 or row.amount < 100000):
            continue
        result.append(dict(code=code, name=row.name, sector=row.industry, kind="stock",
                           market="cn", turnover=round(float(row.amount))))
    return sorted(result, key=lambda x: x["code"])


def sector_sample(rows, seed, limit):
    """Rotate industries first, then sample names by square-root turnover without replacement."""
    buckets = {}
    for x in rows:
        if x["market"] != "cn":
            continue
        u = stable_key(seed, x["code"])
        priority = -math.log(u) / math.sqrt(x["turnover"])
        buckets.setdefault(x["sector"], []).append((priority, x["code"], x))
    order = sorted(buckets, key=lambda k: stable_key(seed, k))
    ranks = {s: sorted(buckets[s]) for s in order}
    out = []
    for i in range(max(map(len, ranks.values()), default=0)):
        for s in order:
            if len(out) >= limit:
                return out
            if i < len(ranks[s]):
                out.append(ranks[s][i][2])
    return out


def universe(catalog, watchlist, signals, dates, cache: Path, *, offline=False, sample=64):
    path = cache / "cn-universe.json"
    current = dates["cn"]
    snapshot = json.loads(path.read_text()) if path.exists() else {}
    if not offline and snapshot.get("day") != current:
        try:
            update = cn_snapshot(current, cache)
            if update["rows"]:
                snapshot = update
                write_atomic(path, json.dumps(snapshot, ensure_ascii=False))
        except Exception as exc:
            logger.warning("CN bulk snapshot unavailable (%s)", type(exc).__name__)
    rows = snapshot.get("rows", []) if snapshot.get("day") == current else []
    with Path(catalog).open(encoding="utf-8-sig") as f:
        base = list(csv.DictReader(f))
    pool = {}
    for item in base:
        if (not valid_code(item["code"], item["market"]) or item["code"] in pool
                or item["kind"] not in {"fund", "etf", "stock"}):
            raise ValueError(f"Invalid or duplicate instrument {item['code']}")
        pool[item["code"]] = dict(item, scope="pool", origin="catalog")
    if not set(BENCHMARK.values()) <= pool.keys():
        raise ValueError("Missing market benchmark")
    watched = {s.strip().upper() for s in watchlist}
    # Explicit exclusions and old recommendations must never silently rejoin the monitor.
    excluded = set()
    if (cache / "exclude.txt").exists():
        excluded = set((cache / "exclude.txt").read_text().upper().split())
    for k in excluded - watched:
        pool.pop(k, None)
    lookup = {x["code"]: x for x in rows}
    names = {s["code"]: s["name"] for s in signals if s.get("name")}
    missing = []
    aliases = {}
    custom = cache / "watch-sectors.json"
    groups = json.loads(custom.read_text()) if custom.exists() else {}
    if not isinstance(groups, dict) or any(not isinstance(v, str) or not v.strip() for v in groups.values()):
        raise ValueError("Invalid watch sector labels")
    themes = Path(catalog).with_name("cross_market_themes.json")
    if themes.is_file():
        tags = {"optical_network": "通信", "memory_storage": "半导体", "compute_chips": "半导体",
                "semiconductor_materials": "半导体", "foundry": "半导体",
                "electronic_interconnect": "电子制造", "ai_cloud_apps": "互联网",
                "compute_power_thermal": "工业", "power_nuclear_grid": "公用事业",
                "battery_lithium": "能源", "industrial_automation": "工业"}
        for theme in json.loads(themes.read_text())["themes"]:
            for code in theme["target_symbols"] + theme["us_proxies"]:
                aliases.setdefault(code, tags.get(theme["id"], theme["label"]))
    for code in sorted(watched):
        market = get_market_for_stock(code)
        if not valid_code(code, market):
            missing.append(code)
            continue
        info = pool.get(code) or lookup.get(code, {})
        pool[code] = dict(market=market, code=code, name=info.get("name") or names.get(code, code),
                          sector=groups.get(code, aliases.get(code, info.get("sector", "未分类"))),
                          kind=info.get("kind", "stock"),
                          scope="watch", origin="watchlist")
    taken = set(pool) | excluded
    for item in sector_sample([r for r in rows if r["code"] not in taken],
                              current, sample):
        sector = item["sector"]
        # Provider industries are finer than the watchlist's research groups.
        for group, pattern in (("电子制造", "电子设备|电子元件|元器件"), ("半导体", "半导体"),
                               ("通信", "通信|电信"), ("医疗", "医药|医疗"), ("金融", "银行|金融|保险"),
                               ("消费", "食品|饮料|零售"), ("工业", "工业|机械|设备制造"), ("软件", "软件")):
            if re.search(pattern, sector):
                sector = group
                break
        pool[item["code"]] = dict(item, scope="pool", sector=sector, origin="tushare")
    for s in signals:
        code = s["code"]
        if code in pool or code in excluded or not valid_code(code, s["market"]):
            continue
        pool[code] = dict(market=s["market"], code=code, name=names.get(code, code), sector="历史",
                          kind="stock", scope="history", origin="archive")
    for s in signals:
        if s.get("anchor_price") and s.get("horizon") == "intraday" and s["code"] in pool:
            pool[s["code"]]["intraday"] = True
    return pool, {"eligible": len(rows), "industrySource": snapshot.get("source") if rows else None,
                  "industryDate": snapshot.get("industry_date") if rows else None, "industries": len({x["sector"] for x in rows}),
                  "sampled": sum(x["origin"] == "tushare" for x in pool.values()),
                  "excluded": len(excluded), "unsupported": missing}


def normalize_bars(frame, end):
    """Reject corrupt OHLC and ambiguous sessions instead of shifting exits forward."""
    if frame is None or frame.empty:
        return pd.DataFrame(columns=FIELDS)
    df = frame.set_index("date")[FIELDS].copy()
    df.index = pd.to_datetime(df.index).strftime("%Y-%m-%d")
    df = df[df.index <= end].sort_index().apply(pd.to_numeric, errors="coerce")
    if df.index.has_duplicates:
        raise ValueError("Duplicate daily bars")
    keep = (df.gt(0) & df.lt(float("inf"))).all(axis=1)
    keep &= (df.high >= df[["open", "close"]].max(axis=1)) & (df.low <= df[["open", "close"]].min(axis=1))
    return df[keep]


def _verified_alternative(code, market, start, day, original):
    """Replace inconsistent OHLC only with a complete series of matching closes."""
    closes = pd.to_numeric(original.set_index("date").close, errors="coerce").sort_index()
    if not closes.gt(0).fillna(False).all() or not original.volume.gt(0).fillna(False).all():
        return None
    closes.index = pd.to_datetime(closes.index).strftime("%Y-%m-%d")
    calendar = get_exchange_calendar(MARKET_EXCHANGE[market])
    expected = calendar.sessions_in_range(closes.index[0], day).strftime("%Y-%m-%d")
    if not closes.index.equals(expected):
        return None
    client = TencentFetcher()
    try:
        other = client.research_bars(code, start, day, adjusted=True)
        valid = normalize_bars(other, day)
    except Exception as exc:
        logger.warning("Alternative daily bars %s unavailable (%s)", code, type(exc).__name__)
        return None
    if (other.attrs.get("price_basis") not in {"day", "qfq"}
            or not valid.index.equals(expected) or not (valid.close - closes).abs().le(1e-6).all()):
        return None
    logger.info("Using complete %s history for %s after inconsistent daily bars", client.name, code)
    return client, other, valid


def _batch_cn(requests, day):
    """Bound the global Baostock session in a separate process."""
    if not requests:
        return {}
    try:
        result = subprocess.run(
            [sys.executable, "-m", "src.services.research_market", day],
            cwd=Path(__file__).resolve().parents[2], input=json.dumps(requests),
            capture_output=True, text=True, check=True, timeout=210,
        )
        return json.loads(result.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        logger.warning("CN historical batch unavailable (%s)", type(exc).__name__)
        return {}


def _cn_worker(requests, day):
    from data_provider.baostock_fetcher import BaostockFetcher
    from src.services.research_industry import _rows

    start = (date.fromisoformat(day) - timedelta(days=465)).isoformat()
    provider = BaostockFetcher()
    daily = {}
    with provider._baostock_session() as bs:
        for code, intraday in requests.items():
            if not valid_code(code, "cn"):
                continue
            item = {}
            for flag in (["2", "3"] if intraday else ["2"]):
                query = bs.query_history_k_data_plus(
                    provider._convert_stock_code(code), fields="date,open,high,low,close,volume",
                    start_date=start, end_date=day, frequency="d", adjustflag=flag,
                )
                try:
                    item[flag] = _rows(query, code, ["date", *FIELDS]).to_dict("records")
                except ValueError:
                    continue
            if "2" in item:
                daily[code] = item
    return daily


def _needs_refresh(item, previous, day):
    """Decide on the last visible bar before either batch or individual retrieval."""
    latest = next((row for row in reversed(previous.get("rows", [])) if row[0] <= day), None)
    if latest is None:
        return True
    if item["scope"] == "follow" and item.get("follow_until"):
        # Recorded draws use open-to-close windows and stop requiring data at maturity.
        return latest[0] < min(day, date.fromisoformat(item["follow_until"]).isoformat())
    if item.get("intraday") and None in latest[-len(_RAW_FIELDS):]:
        return True
    return item["scope"] != "history" and (latest[0] < day or not previous.get("source"))


def get_bars(pool, dates, cache, *, offline=False, provider=None):
    """Use one consistent daily series per code, never stitch prices from other providers."""
    batch_codes = {
        code for code, item in pool.items()
        if provider is None and item["market"] == "cn" and item["kind"] == "stock"
        and item["scope"] in {"pool", "history", "follow"}
    }
    pending = {}
    if not offline:
        for code in sorted(batch_codes):
            path = cache / "bars" / f"{code}.json"
            previous = json.loads(path.read_text()) if path.is_file() else {}
            if _needs_refresh(pool[code], previous, dates["cn"]):
                pending[code] = bool(pool[code].get("intraday"))
    batch = _batch_cn(pending, dates["cn"])
    if provider is None:
        provider = LongbridgeDailyCLI if LongbridgeDailyCLI.configured() else TencentFetcher

    def load(item):
        code = item["code"]
        day = dates[item["market"]]
        if not valid_code(code, item["market"]):
            raise ValueError("Unexpected symbol")
        path = cache / "bars" / f"{code}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        bars = pd.DataFrame(previous.get("rows", []), columns=["date", *FIELDS, *_RAW_FIELDS])
        bars = bars[bars.date <= day].set_index("date")
        if not offline and _needs_refresh(item, previous, day):
            try:
                start = (date.fromisoformat(day) - timedelta(days=465)).isoformat()
                client = provider()
                from_batch = code in batch_codes
                if from_batch:
                    raw = pd.DataFrame(batch[code]["2"])
                    raw.attrs["price_basis"] = "qfq"
                else:
                    raw = client.research_bars(code, start, day, adjusted=True)
                fresh = normalize_bars(raw, day)
                if (not from_batch and provider is LongbridgeDailyCLI and item["scope"] == "watch"
                        and len(fresh) < len(raw)):
                    alternative = _verified_alternative(code, item["market"], start, day, raw)
                    if alternative is not None:
                        client, raw, fresh = alternative
                if len(fresh) and (not len(bars) or fresh.index[-1] >= bars.index[-1]):
                    # Permit normal window expiry and individual suspensions. A capped
                    # response must not erase a full lookback still within the request.
                    retained = bars.index[bars.index >= start]
                    if len(retained) >= _WARMUP and (
                        len(fresh) < _WARMUP or len(retained.difference(fresh.index)) >= _WARMUP
                    ):
                        raise ValueError("Short refresh")
                    basis = raw.attrs["price_basis"]
                    orig = fresh if basis == "day" else None
                    if orig is None and item.get("intraday"):
                        try:
                            unadjusted = (pd.DataFrame(batch[code]["3"]) if from_batch
                                          else client.research_bars(code, start, day, adjusted=False))
                            orig = normalize_bars(unadjusted, day)
                        except Exception as exc:
                            logger.warning("Missing raw daily marks %s (%s)", code, type(exc).__name__)
                    source = "Baostock" if from_batch else client.name
                    # Raw marks are date-specific. Keep same-source marks on overlap
                    # during partial outages, without carrying any price to another day.
                    marks = pd.DataFrame(index=fresh.index, columns=_RAW_FIELDS, dtype=float)
                    if previous.get("source") == source:
                        marks.update(bars[_RAW_FIELDS])
                    if orig is not None:
                        marks.update(orig[["high", "low", "close"]].add_prefix("raw_"))
                    fresh[_RAW_FIELDS] = marks
                    previous = {"basis": basis, "source": source,
                                "name": raw.attrs.get("instrument_name"),
                                "rows": json.loads(fresh.reset_index().to_json(orient="values", double_precision=9))}
                    write_atomic(path, json.dumps(previous, ensure_ascii=False, allow_nan=False))
                    bars = fresh
            except Exception as exc:
                logger.warning("Daily bars %s unavailable (%s)", code, type(exc).__name__)
            finally:
                if code not in batch_codes:
                    time.sleep(0.5)
        item["basis"] = previous.get("basis", "missing")
        bars.attrs["price_basis"] = item["basis"]
        item["provider"] = previous.get("source", "missing")
        item["history_gaps"] = None
        if not bars.empty:
            calendar = get_exchange_calendar(MARKET_EXCHANGE[item["market"]])
            sessions = calendar.sessions_in_range(bars.index[0], bars.index[-1])
            item["history_gaps"] = len(sessions.difference(pd.DatetimeIndex(bars.index)))
        if previous.get("name") and item["scope"] == "watch":
            item["name"] = previous["name"]
        return code, bars

    with ThreadPoolExecutor(max_workers=2) as workers:
        frames = dict(workers.map(load, pool.values()))
    names_file = cache / "names.json"
    names = json.loads(names_file.read_text()) if names_file.is_file() else {}
    if not offline and provider is LongbridgeDailyCLI and names.get("dates") != dates:
        watched = [code for code, item in pool.items() if item["scope"] == "watch"]
        try:
            labels = {}
            for offset in range(0, len(watched), 25):
                labels.update(provider().names(watched[offset:offset + 25]))
            names = {"dates": dates, "labels": labels}
            write_atomic(names_file, json.dumps(names, ensure_ascii=False))
        except Exception as exc:
            logger.warning("Instrument labels unavailable (%s)", type(exc).__name__)
    for code, label in names.get("labels", {}).items():
        if code in pool and label:
            pool[code]["name"] = label
    return frames


if __name__ == "__main__":
    from contextlib import redirect_stdout

    with redirect_stdout(sys.stderr):
        data = _cn_worker(json.load(sys.stdin), sys.argv[1])
    print(json.dumps(data))
