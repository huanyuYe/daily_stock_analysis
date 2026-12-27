"""Research inputs, membership precedence and provider/cache boundaries."""

import json
import subprocess
from types import SimpleNamespace

import pandas as pd
import pytest

from src.services import research_market as market


DAY = "2026-11-25"
DATES = {"cn": DAY, "us": DAY, "hk": DAY}
CATALOG = """market,code,name,sector,kind
cn,510300,沪深300,宽基,etf
hk,HK02800,盈富基金,宽基,etf
us,SPY,SPDR,宽基,etf
us,ABC,Example,消费,stock
"""


def _cn(code, sector="银行"):
    return dict(code=code, market="cn", sector=sector, name=code, kind="stock", turnover=200000)


def _raw(n=3, day=DAY, basis="qfq"):
    frame = pd.DataFrame(dict(
        date=pd.bdate_range(end=day, periods=n), open=99., close=100., high=102., low=98., volume=100000.,
    ))
    frame.attrs.update(price_basis=basis, instrument_name="Example")
    return frame


def test_cn_filters_precede_sector_sampling_and_duplicate_joins_are_rejected():
    codes = ["000001", "600002", "300003", "688004", "600005", "600006", "600007", "600008", "920001"]
    basics = pd.DataFrame(dict(ts_code=codes, name="普通", industry="银行", list_date="20200101"))
    quotes = pd.DataFrame(dict(ts_code=codes, trade_date="20261125", amount=100000, close=50.))
    basics.loc[2, "name"] = "*ST风险"
    basics.loc[3, "name"] = "退市股"
    basics.loc[4, "industry"] = " "
    basics.loc[5, "list_date"] = "20261101"
    quotes.loc[6, "trade_date"] = "20261124"
    quotes.loc[7, "amount"] = 99999
    assert [r["code"] for r in market.eligible_cn(basics, quotes, DAY)] == codes[:2]
    with pytest.raises(pd.errors.MergeError):
        market.eligible_cn(basics, pd.concat([quotes, quotes]), DAY)


def test_bulk_quote_cache_and_industry_fallback_are_bound_to_session(tmp_path, monkeypatch):
    calls = []

    class Bulk:
        def _call_api_with_rate_limit(self, api, **kwargs):
            calls.append(api)
            if api == "daily":
                return pd.DataFrame([dict(ts_code="000001.SZ", trade_date="20261125", amount=1e6, close=50.)])
            raise TimeoutError

    directory = pd.DataFrame([dict(ts_code="000001.SZ", name="银行", industry="银行", list_date="20000101")])
    directory.attrs.update(industry_source="local", industry_date="2026-11-24")
    monkeypatch.setattr("data_provider.tushare_fetcher.TushareFetcher", Bulk)
    monkeypatch.setattr("src.services.research_industry.fallback_basics", lambda *args: directory)
    result = market.cn_snapshot(DAY, tmp_path)
    assert result["source"] == "local" and result["industry_date"] == "2026-11-24"
    assert result["rows"][0]["code"] == "000001"
    assert market.cn_snapshot(DAY, tmp_path) == result
    assert calls == ["daily", "stock_basic", "stock_basic"]
    with pytest.raises(ValueError, match="expected session"):
        market.cn_snapshot("2026-11-26", tmp_path)


def test_sector_round_robin_deterministic_without_replacement():
    rows = [_cn(f"{i:06d}", str(i % 3)) for i in range(18)]
    rows.append(dict(_cn("ABC"), market="us"))
    picks = market.sector_sample(rows, DAY, 7)
    assert picks == market.sector_sample(reversed(rows), DAY, 7)
    assert len({r["code"] for r in picks}) == 7 and all(r["market"] == "cn" for r in picks)
    for start in (0, 3):
        assert len({r["sector"] for r in picks[start:start + 3]}) == 3


def test_offline_membership_priority_exclusions_and_stale_snapshot(tmp_path, monkeypatch):
    monkeypatch.setattr(market, "cn_snapshot", lambda *a: pytest.fail("Unexpected network request"))
    catalog = tmp_path / "assets.csv"
    catalog.write_text(CATALOG, encoding="utf-8")
    snapshot = {"day": DAY, "rows": [_cn("000001"), _cn("000002"), _cn("000003")], "source": "local"}
    (tmp_path / "cn-universe.json").write_text(json.dumps(snapshot))
    (tmp_path / "exclude.txt").write_text("000002 abc")
    signals = [dict(code=code, market="us", horizon="intraday", anchor_price=2) for code in ("OLD", "ABC")]
    args = (catalog, ["000001", "spy", "???", "SPY"], signals)
    pool, stats = market.universe(*args, DATES, tmp_path, offline=True)
    assert "ABC" not in pool and "000002" not in pool
    assert pool["SPY"]["kind"] == "etf" and pool["SPY"]["scope"] == pool["000001"]["scope"] == "watch"
    assert pool["OLD"]["scope"] == "history" and pool["OLD"]["intraday"]
    assert pool["000003"]["origin"] == "tushare" and pool["000003"]["sector"] == "金融"
    assert stats["sampled"] == 1 and stats["eligible"] == 3 and stats["unsupported"] == ["???"]
    later, stats = market.universe(*args, {"cn": "2026-11-26"}, tmp_path, offline=True)
    assert "000003" not in later and stats["eligible"] == 0 and stats["industrySource"] is None


@pytest.mark.parametrize("body", [
    CATALOG + "us,SPY,Duplicate,宽基,etf\n",
    CATALOG + "us,../FILE,Invalid,消费,stock\n",
    CATALOG.replace("HK02800", "HK00001"),
])
def test_invalid_catalog_is_rejected(body, tmp_path):
    catalog = tmp_path / "assets.csv"
    catalog.write_text(body, encoding="utf-8")
    with pytest.raises(ValueError):
        market.universe(catalog, [], [], DATES, tmp_path, offline=True)


def test_normalize_bars_excludes_future_and_corrupt_ohlcv():
    raw = _raw(7, "2026-11-26")
    raw.loc[0, "low"] = 100
    raw.loc[1, "high"] = 90
    raw.loc[2, "open"] = float("inf")
    raw.loc[3, "volume"] = 0
    raw.loc[4, "close"] = float("nan")
    assert list(market.normalize_bars(raw, DAY).index) == [DAY]
    with pytest.raises(ValueError, match="Duplicate"):
        market.normalize_bars(pd.concat([raw, raw]), DAY)


def test_overnight_and_intraday_prices_remain_separate_and_offline_obeys_cutoff(tmp_path, monkeypatch):
    calls = []

    class Provider:
        name = "stub"

        def research_bars(self, code, start, end, adjusted):
            calls.append(adjusted)
            return _raw() if adjusted else _raw(basis="day").assign(close=101.)

    monkeypatch.setattr(market, "time", SimpleNamespace(sleep=lambda _: None))
    pool = {"ABC": dict(code="ABC", market="us", scope="watch", kind="stock")}
    initial = market.get_bars(pool, DATES, tmp_path, provider=Provider)
    assert initial["ABC"].raw_close.isna().all()
    pool["ABC"]["intraday"] = True
    frames = market.get_bars(pool, DATES, tmp_path, provider=Provider)
    assert pool["ABC"]["name"] == "Example" and pool["ABC"]["provider"] == Provider.name
    assert frames["ABC"].attrs["price_basis"] == "qfq"
    assert (frames["ABC"].close == 100).all() and (frames["ABC"].raw_close == 101).all()
    market.get_bars(pool, DATES, tmp_path, provider=Provider)
    cached = market.get_bars(pool, dict(DATES, us="2026-11-24"), tmp_path, provider=Provider, offline=True)
    assert calls == [True, True, False] and cached["ABC"].index[-1] == "2026-11-24"


def test_archived_cn_request_reopens_only_for_missing_intraday_marks(tmp_path, monkeypatch):
    def batch(requests, day):
        if not requests:
            return {}
        calls.append(requests)
        daily = {"2": _raw().to_dict("records")}
        if requests["000001"]:
            daily["3"] = _raw().assign(close=101.).to_dict("records")
        return {"000001": daily}

    calls = []
    monkeypatch.setattr(market, "_batch_cn", batch)
    monkeypatch.setattr(market.LongbridgeDailyCLI, "configured", staticmethod(lambda: True))
    pool = {"000001": dict(_cn("000001"), scope="history")}
    market.get_bars(pool, DATES, tmp_path)
    later = dict(DATES, cn="2026-11-26")
    market.get_bars(pool, later, tmp_path)
    pool["000001"]["intraday"] = True
    result = market.get_bars(pool, later, tmp_path)
    assert calls == [{"000001": False}, {"000001": True}]
    assert (result["000001"].raw_close == 101.).all() and pool["000001"]["provider"] == "Baostock"


@pytest.fixture(params=["us", "cn"])
def daily_source(request, tmp_path, monkeypatch):
    """Exercise both the individual quote client and the bulk CN path."""
    region = request.param
    code = "000001" if region == "cn" else "ABC"
    item = dict(code=code, market=region, scope="pool", kind="stock", intraday=True)
    state = SimpleNamespace(calls=[], days=3, raw_days=3, item=item)

    class Client:
        name = "LongbridgeCLI"

        def research_bars(self, code, start, end, adjusted):
            if adjusted:
                state.calls.append(end)
                return _raw(state.days, end)
            if not state.raw_days:
                raise TimeoutError
            return _raw(state.raw_days, end, "day").assign(high=110., low=90., close=101.)

    def batch(requests, day):
        if not requests:
            return {}
        assert requests == {code: bool(item.get("intraday"))}
        rows = {"2": Client().research_bars(code, None, day, True).to_dict("records")}
        if requests[code] and state.raw_days:
            rows["3"] = Client().research_bars(code, None, day, False).to_dict("records")
        return {code: rows}

    def load(day, *, offline=False):
        return market.get_bars(
            {code: item}, dict(DATES, **{region: day}), tmp_path, offline=offline,
            provider=Client if region == "us" else None,
        )[code]

    monkeypatch.setattr(market, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(market, "_batch_cn", batch)
    monkeypatch.setattr(market.LongbridgeDailyCLI, "configured", staticmethod(lambda: False))
    state.load = load
    state.path = tmp_path / "bars" / f"{code}.json"
    return state


def test_raw_outage_keeps_same_source_marks_and_retries_incomplete_tail(daily_source):
    source = daily_source
    prior = "2026-11-24"
    source.load(prior)
    source.raw_days = 0
    refreshed = source.load(DAY)
    assert refreshed.index[-1] == DAY and refreshed.loc[DAY, "close"] == 100.
    columns = ["raw_high", "raw_low", "raw_close"]
    assert refreshed.loc[prior, columns].tolist() == [110., 90., 101.]
    assert refreshed.loc[DAY, columns].isna().all()
    source.raw_days = 1
    cached = source.load(DAY, offline=True)
    assert cached.loc[prior, columns].tolist() == [110., 90., 101.]
    assert cached.loc[DAY, columns].isna().all()
    repaired = source.load(DAY)
    assert (repaired.raw_close == 101.).all()
    assert (source.load(DAY).raw_close == 101.).all()
    assert source.calls == [prior, DAY, DAY]


def test_raw_outage_never_imports_another_providers_marks(daily_source):
    source = daily_source
    source.load("2026-11-24")
    previous = json.loads(source.path.read_text())
    previous["source"] = "OtherProvider"
    source.path.write_text(json.dumps(previous))
    source.raw_days = 0
    bars = source.load(DAY)
    assert bars.index[-1] == DAY and source.item["provider"] != "OtherProvider"
    assert bars[["raw_high", "raw_low", "raw_close"]].isna().all().all()


def test_follow_refresh_stops_at_target_even_if_raw_marks_are_missing(daily_source):
    source = daily_source
    source.item.update(scope="follow", follow_until=DAY)
    source.raw_days = 0
    prior, later = "2026-11-24", "2026-11-27"
    for day in [prior, prior, DAY, later]:
        bars = source.load(day)
        assert bars.index[-1] == min(day, DAY)
    assert source.calls == [prior, DAY]
    del source.item["follow_until"]
    source.item["intraday"] = False
    assert source.load(later).index[-1] == later
    assert source.calls == [prior, DAY, later]


@pytest.mark.parametrize(("old_count", "new_count"), [(61, 60), (299, 60), (299, 61), (299, 90)])
def test_capped_refresh_cannot_replace_a_longer_usable_history(daily_source, old_count, new_count):
    source = daily_source
    source.item["intraday"] = False
    source.days = old_count
    prior = source.load("2026-11-24")
    before = source.path.read_bytes()
    source.days = new_count
    frame = source.load(DAY)
    assert frame.index.equals(prior.index)
    assert source.path.read_bytes() == before


def test_rolling_history_can_retire_old_bars_and_keeps_real_gaps_visible(tmp_path, monkeypatch):
    from src.core.trading_calendar import get_exchange_calendar

    calendar = get_exchange_calendar("XNYS")
    gap = "2026-05-18"

    class Provider:
        name = "stub"

        def research_bars(self, code, start, end, adjusted):
            dates = calendar.sessions_in_range(start, end).strftime("%Y-%m-%d")
            if end == DAY:
                dates = dates[dates != gap]
            return _raw(len(dates)).assign(date=dates)

    monkeypatch.setattr(market, "time", SimpleNamespace(sleep=lambda _: None))
    pool = {"ABC": dict(code="ABC", market="us", scope="watch", kind="stock")}
    prior = market.get_bars(pool, dict(DATES, us="2026-06-01"), tmp_path, provider=Provider)["ABC"]
    assert gap in prior.index
    latest = market.get_bars(pool, DATES, tmp_path, provider=Provider)["ABC"]
    assert len(prior.index.difference(latest.index)) > 61
    assert latest.index[-1] == DAY and gap not in latest.index
    assert pool["ABC"]["history_gaps"] == 1
    cached = market.get_bars(pool, DATES, tmp_path, offline=True)["ABC"]
    assert cached.index.equals(latest.index) and pool["ABC"]["history_gaps"] == 1


def test_short_or_failed_refresh_preserves_prior_series_and_source(tmp_path, monkeypatch):
    class Provider:
        name = "stub"

        def research_bars(self, code, start, end, adjusted):
            if end == DAY:
                return _raw(65)
            if end == "2026-11-27":
                return _raw(1, end)
            raise TimeoutError

    monkeypatch.setattr(market, "time", SimpleNamespace(sleep=lambda _: None))
    pool = {"ABC": dict(code="ABC", market="us", scope="watch", kind="stock")}
    market.get_bars(pool, DATES, tmp_path, provider=Provider)
    path = tmp_path / "bars" / "ABC.json"
    before = path.read_bytes()
    for end in ("2026-11-27", "2026-11-30"):
        frame = market.get_bars(pool, dict(DATES, us=end), tmp_path, provider=Provider)["ABC"]
        assert len(frame) == 65 and frame.index[-1] == DAY and path.read_bytes() == before
        assert pool["ABC"]["provider"] == Provider.name and frame.attrs["price_basis"] == "qfq"


@pytest.mark.parametrize("case", ["complete", "changed", "partial", "corrupt", "timeout", "halt", "clean"])
def test_watch_ohlc_fallback_requires_an_entire_verified_series(tmp_path, monkeypatch, case):
    code = "HK00001"
    pool = {code: dict(code=code, market="hk", kind="stock", scope="watch", intraday=True)}
    calls = []

    def primary(self, symbol, start, end, *, adjusted):
        frame = _raw(basis="qfq" if adjusted else "day")
        if case == "halt":
            frame.loc[1, "volume"] = 0.
        elif case != "clean":
            frame.loc[1, "open"] = 105.
        return frame

    def alternate(self, symbol, start, end, *, adjusted):
        calls.append((symbol, adjusted))
        frame = _raw(basis="day").assign(high=104.)
        if case == "changed":
            frame.loc[1, "close"] += 1.
        if case == "partial":
            return frame.iloc[1:]
        if case == "corrupt":
            frame.loc[1, "low"] = 101.
        if case == "timeout":
            raise TimeoutError
        return frame

    monkeypatch.setattr(market, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(market.LongbridgeDailyCLI, "research_bars", primary)
    monkeypatch.setattr(market.TencentFetcher, "research_bars", alternate)
    (tmp_path / "names.json").write_text(json.dumps({"dates": DATES}))
    bars = market.get_bars(pool, DATES, tmp_path, provider=market.LongbridgeDailyCLI)[code]
    assert calls == ([] if case in {"clean", "halt"} else [(code, True)])
    if case == "complete":
        assert pool[code]["provider"] == market.TencentFetcher.name
        assert bars.attrs["price_basis"] == "day" and len(bars) == 3
        assert (bars.high == 104.).all() and (bars.raw_high == 104.).all()
    else:
        assert pool[code]["provider"] == market.LongbridgeDailyCLI.name
        assert bars.attrs["price_basis"] == "qfq" and (bars.high == 102.).all()
        assert pool[code]["history_gaps"] == (0 if case == "clean" else 1)
    cached = market.get_bars(pool, DATES, tmp_path, offline=True)[code]
    pd.testing.assert_frame_equal(cached, bars, check_dtype=False)
    assert cached.attrs["price_basis"] == bars.attrs["price_basis"]


def test_cn_batch_timeout_does_not_spill_into_per_code_requests(tmp_path, monkeypatch):
    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], timeout=kwargs["timeout"])

    class Provider:
        @staticmethod
        def configured():
            return True

        def research_bars(self, *args, **kwargs):
            pytest.fail("Unexpected provider fallback")

    monkeypatch.setattr(market, "subprocess", SimpleNamespace(
        run=timeout, SubprocessError=subprocess.SubprocessError,
    ))
    monkeypatch.setattr(market, "LongbridgeDailyCLI", Provider)
    pool = {"000001": dict(_cn("000001"), scope="pool")}
    result = market.get_bars(pool, DATES, tmp_path)
    assert result["000001"].empty and pool["000001"]["provider"] == "missing"
