"""Generate a local-only research report and retain immutable discovery observations."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path

from src.core.trading_calendar import MARKET_EXCHANGE, get_effective_trading_date, get_exchange_calendar, get_market_now
from src.services.research_market import BENCHMARK, get_bars, universe, write_atomic
from src.services.research_outcomes import action_window, evaluate_actions
from src.services.research_rotation import replay_rotation
from src.services.research_rules import evaluate_rules
from src.services.research_selection import discover
from src.services.research_signals import load_signals

logger = logging.getLogger(__name__)
_COLUMNS = ("market", "code", "day", "phase", "action", "score", "horizon", "status", "basis",
            "entry_day", "exit_day", "raw", "effect", "excess", "source")


def as_html(template, payload):
    """Single-file page. Never interpolate a name, title or provider response as HTML."""
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    safe = data.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    if template.count("__RESEARCH_JSON__") != 1:
        raise ValueError("Missing or duplicate data placeholder")
    return template.replace("__RESEARCH_JSON__", safe)


def watch_codes(configured, cache, *, offline):
    """Mirror scheduled US/HK holdings, keeping the explicit CN subscriptions intact."""
    watched = {str(x).strip().upper() for x in configured}
    path = cache / "portfolio-symbols.json"
    status = "offline"
    if not offline:
        from src.brokers.futu.portfolio import load_futu_stock_codes
        from src.core.trading_calendar import get_market_for_stock

        try:
            extra = {s.upper() for s in load_futu_stock_codes() if get_market_for_stock(s) in {"hk", "us"}}
            write_atomic(path, json.dumps(sorted(extra)))
            status = "ok"
        except Exception as exc:
            status = "cached" if path.exists() else "unavailable"
            logger.warning("Read-only holdings unavailable (%s)", type(exc).__name__)
    if path.exists():
        exclude = cache / "exclude.txt"
        blocked = set(exclude.read_text().upper().split()) if exclude.is_file() else set()
        watched.update(set(json.loads(path.read_text())) - blocked)
    return watched, status


def _records(cache, now):
    """Read only visible observations. A completed window survives rolling bar expiry."""
    records = {}
    for path in sorted((cache / "draws").glob("*.json")):
        obs = json.loads(path.read_text())
        if datetime.fromisoformat(obs["as_of"]) <= now:
            records[path.name] = obs
    return records


def _discovery_ledger(cache, now, dates, pool, picks, bars, cost_bps, offline, *, pending=None):
    """Prepare observations for publication. Never persist an unrendered draw."""
    observations = _records(cache, now)
    selected = []
    for market, day in dates.items():
        path = cache / "draws" / f"{market}-{day}.json"
        current = [x for x in picks if x["market"] == market]
        if path.exists():
            if path.name not in observations:
                continue
            current = observations[path.name]["picks"]
        current = [
            item for item in current if pool.get(item["code"], {}).get("scope") == "pool"
            and item["code"] in bars and not bars[item["code"]].empty
            and bars[item["code"]].index[-1] == day
        ]
        selected.extend(current)
        if current and not offline and not path.exists():
            obs = {"as_of": now.isoformat(), "picks": current}
            observations[path.name] = obs
            if pending is not None:
                pending[path] = obs

    events = []
    for obs in observations.values():
        for item in obs["picks"]:
            events.append(dict(market=item["market"], code=item["code"], as_of=obs["as_of"],
                               bucket=item.get("bucket"), action="watch", phase="scan", horizon="5d"))
    events.sort(key=lambda s: (s["as_of"], s["code"]))
    results = evaluate_actions(events, bars, dates, cost_bps=cost_bps)
    for event, row in zip(events, results):
        row["bucket"] = event["bucket"]
        # A record is sealed only when all five trading days have been observed.
        path = _settlement_path(cache, event)
        if path.is_file():
            saved = json.loads(path.read_text())
            if saved["exit_day"] <= dates[row["market"]]:
                row.update(saved)
        elif row["status"] == "ok" and not offline and pending is not None:
            pending[path] = dict(row)
        row["net"] = round(row["raw"] - 2 * cost_bps / 100, 4) if row["status"] == "ok" else None
    return selected, results


def _settlement_path(cache, event):
    identity = f'{event["market"]}:{event["code"]}:{event["as_of"]}'
    return cache / "settled" / (hashlib.sha256(identity.encode()).hexdigest() + ".json")


def _follow_previous(cache, pool, now):
    """Fetch a retired candidate only through its outstanding five-session window."""
    excluded = set((cache / "exclude.txt").read_text().upper().split()) if (cache / "exclude.txt").is_file() else set()
    for sample in _records(cache, now).values():
        for item in sample["picks"]:
            code = item["code"]
            previous = pool.get(code, {})
            if code in excluded or previous.get("scope") in {"watch", "pool"}:
                continue
            if _settlement_path(cache, {**item, "as_of": sample["as_of"]}).exists():
                continue
            market = item["market"]
            stamp = get_market_now(market, current_time=datetime.fromisoformat(sample["as_of"]))
            _, sessions = action_window(market, stamp, "5d")
            end = max(previous.get("follow_until", ""), sessions[-1])
            pool[code] = {**item, **previous, "scope": "follow", "origin": "draw", "follow_until": end}


def publish_research(output, template, payload, pending):
    """Commit new ledgers and the page together under the CLI's exclusive cache lock."""
    page = as_html(template, payload)
    created = []
    try:
        for path, record in pending.items():
            if path.exists():
                raise FileExistsError(f"Research record already exists: {path.name}")
            write_atomic(path, json.dumps(record, ensure_ascii=False, allow_nan=False))
            created.append(path)
        write_atomic(output, page)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise


def _rotation(cache, pool, bars, dates, cost_bps, pending):
    """Persist a separate first signal per market so rolling history cannot rephase the backtest."""
    paths = {m: cache / "rotation" / f"{m}.json" for m in dates}
    anchors = {m: json.loads(path.read_text())["signal_day"] for m, path in paths.items() if path.exists()}
    result = replay_rotation(pool, bars, dates, cost_bps=cost_bps, anchors=anchors)
    for market, series in result.items():
        if market not in anchors and series["curve"] and pending is not None:
            pending[paths[market]] = {"signal_day": series["curve"][0]["signal_day"]}
    return result


def _watch_activity(dates, pool, outcomes):
    """Count observed sessions separately from decisions to act or open exposure."""
    recent = {}
    for market, day in dates.items():
        cal = get_exchange_calendar(MARKET_EXCHANGE[market])
        recent[market] = set(cal.sessions_window(day, -20).strftime("%Y-%m-%d"))
    by_code = defaultdict(lambda: defaultdict(set))
    for event in outcomes:
        if event["day"] in recent.get(event["market"], ()):
            by_code[event["code"]][event["day"]].add(event["action"])
    for code, item in pool.items():
        if item["scope"] != "watch":
            continue
        days = by_code[code]
        item["observed"] = len(days)
        item["active_days"] = sum(bool(a & {"buy", "add", "sell", "reduce"}) for a in days.values())
        item["entry_days"] = sum(bool(a & {"buy", "add"}) for a in days.values())
        item["last_observed"] = max(days, default=None)


def build_research(*, now: datetime, reports: Path, database: Path, catalog: Path,
                   watchlist, cache: Path, offline=False, cost_bps=10, sample=64, pending=None, clock=None):
    if now.utcoffset() is None or not 0 <= cost_bps <= 100 or not 1 <= sample <= 256:
        raise ValueError("Invalid research time, fee or sample size")
    dates = {}
    for market, key in MARKET_EXCHANGE.items():
        if market not in BENCHMARK:
            continue
        end = get_effective_trading_date(market, now)
        cal = get_exchange_calendar(key)
        if not cal.is_session(end) or cal.session_close(end) > now:
            raise RuntimeError(f"Unverified latest session for {market}")
        dates[market] = end.isoformat()
    signals = load_signals(reports, as_of=now, database=database)
    watched, portfolio = watch_codes(watchlist, cache, offline=offline)
    pool, stats = universe(catalog, watched, signals, dates, cache, offline=offline, sample=sample)
    _follow_previous(cache, pool, now)
    bars = get_bars(pool, dates, cache, offline=offline)
    outcomes = evaluate_actions(signals, bars, dates, cost_bps=cost_bps)
    for event, signal in zip(outcomes, signals):
        event["source"] = signal["source"]
    _watch_activity(dates, pool, outcomes)
    rules = evaluate_rules(pool, bars, dates, cost_bps=cost_bps)
    pending = pending if not offline else None
    rotation = _rotation(cache, pool, bars, dates, cost_bps, pending)
    picks, counts = discover(pool, bars, dates)
    instruments = []
    for code, item in sorted(pool.items()):
        if item["scope"] in ("history", "follow"):
            continue
        frame = bars[code]
        last = frame.index[-1] if not frame.empty else None
        row = dict(item, day=last, count=len(frame), fresh=last == dates[item["market"]],
                   rules=rules["current"].get(code, []))
        if not frame.empty:
            row["price"] = round(float(frame.close.iloc[-1]), 4)
            calendar = get_exchange_calendar(MARKET_EXCHANGE[item["market"]])
            recent = calendar.sessions_window(last, -20).strftime("%Y-%m-%d").tolist() if calendar.is_session(last) else []
            for n in (5, 10, 20):
                valid = len(frame) >= n and frame.index[-n:].tolist() == recent[-n:]
                row[f"ma{n}"] = round(float(frame.close.tail(n).mean()), 4) if valid else None
        instruments.append(row)
    if not any(r["fresh"] and r["scope"] == "watch" for r in instruments):
        raise RuntimeError("No current subscriptions available. Previous report preserved.")
    published = clock() if clock is not None else now
    if any(get_effective_trading_date(m, published).isoformat() != d for m, d in dates.items()):
        raise RuntimeError("A market closed during refresh. Retry with the new cutoff.")
    picks, forward = _discovery_ledger(cache, published, dates, pool, picks, bars, cost_bps, offline, pending=pending)
    return {
        "generated": published.isoformat(timespec="seconds"), "dates": dates, "cost": cost_bps,
        "portfolio": portfolio, "discovery": stats, "eligible": counts,
        "assets": instruments, "picks": picks, "forward": forward, "rotation": rotation, "rules": rules,
        "profile": dict(Counter(x["strategy"] for x in signals)),
        "columns": _COLUMNS, "actions": [[x.get(k) for k in _COLUMNS] for x in outcomes],
    }
