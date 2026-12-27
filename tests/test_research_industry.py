"""The fallback universe uses dated industry membership and effective IPO dates."""

from __future__ import annotations

from datetime import date, timedelta
import json
import os
import subprocess

import pytest

from src.services import research_industry as source


_DAY = "2025-12-19"
_SECTORS = """updateDate,code,code_name,industry,industryClassification
2025-12-15,sh.600000,浦发银行,J66货币金融服务,证监会行业分类
2025-12-15,sz.000001,平安银行,J66货币金融服务,证监会行业分类
"""
_BASIC = """code,code_name,ipoDate,outDate,type,status
sh.600000,最新名称,1999-11-10,,1,1
sz.000001,另一名称,1991-04-03,2026-01-05,1,0
"""


def _cache(root, sectors=_SECTORS, basic=_BASIC):
    (root / "cn-sectors.csv").write_text(sectors, encoding="utf-8-sig")
    (root / "cn-basic.csv").write_text(basic, encoding="utf-8")


def test_offline_ignores_future_names_and_status_and_enforces_ipo_and_delisting_boundaries(tmp_path):
    sectors = _SECTORS + """2025-12-15,sh.600001,未来上市,C26制造业,证监会行业分类
2025-12-15,sh.600002,已退市,C26制造业,证监会行业分类
2025-12-15,sh.600003,错误日期,C26制造业,证监会行业分类
2025-12-15,sh.600004,没有行业,,证监会行业分类
2025-12-15,sh.600005,非个股,C26制造业,证监会行业分类
2025-12-22,sh.600000,未来名称,C39未来分类,证监会行业分类
"""
    basic = _BASIC + """sh.600001,未来上市,2025-12-22,,1,1
sh.600002,已退市,2001-05-01,2025-12-19,1,0
sh.600003,错误日期,2001-05-01,invalid,1,0
sh.600004,没有行业,2008-10-20,,1,1
sh.600005,非个股,2008-10-20,,2,1
"""
    _cache(tmp_path, sectors, basic)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    result = source.fallback_basics(_DAY, tmp_path, offline=True)
    assert result.to_dict("records") == [
        dict(ts_code="600000.SH", name="浦发银行", industry="货币金融服务", list_date="19991110"),
        dict(ts_code="000001.SZ", name="平安银行", industry="货币金融服务", list_date="19910403"),
    ]
    assert result.attrs == {"industry_date": "2025-12-15", "industry_source": "baostock"}
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("sectors", [
    _SECTORS.replace("2025-12-15", "2025-12-20"),
    _SECTORS.replace("2025-12-15", "2025-12-12"),
    _SECTORS.replace("sz.000001", "sh.600000"),
    "invalid,data\n1,2\n",
])
def test_invalid_stale_or_future_industry_data_never_selects_members_offline(tmp_path, sectors):
    _cache(tmp_path, sectors)
    assert source.fallback_basics(_DAY, tmp_path, offline=True).empty


def test_replacing_expired_basic_cache_does_not_requery_dated_industries(tmp_path, monkeypatch):
    _cache(tmp_path)
    os.utime(tmp_path / "cn-basic.csv", (0, 0))
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert command[-2:] == [_DAY, "basic"]
        assert 0 < kwargs["timeout"] <= 90 and kwargs["check"]
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"basic": _BASIC}))

    monkeypatch.setattr(source.subprocess, "run", run)
    assert source.fallback_basics(_DAY, tmp_path, offline=True).empty
    assert len(source.fallback_basics(_DAY, tmp_path)) == 2
    assert len(source.fallback_basics(_DAY, tmp_path)) == 2
    assert len(calls) == 1


def test_timeout_does_not_publish_or_substitute_expired_industries(tmp_path, monkeypatch):
    _cache(tmp_path, _SECTORS.replace("2025-12-15", "2025-11-01"))
    before = (tmp_path / "cn-sectors.csv").read_bytes()

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("worker", kwargs["timeout"])

    monkeypatch.setattr(source.subprocess, "run", timeout)
    assert source.fallback_basics(_DAY, tmp_path).empty
    assert (tmp_path / "cn-sectors.csv").read_bytes() == before


def test_provider_page_failure_discards_partial_rows():
    class Interrupted:
        fields = source._FIELDS["basic"]
        error_code = "0"
        count = 0

        def next(self):
            if self.count == 0:
                return True
            self.error_code = "failed"
            return False

        def get_row_data(self):
            self.count += 1
            return _BASIC.splitlines()[1].split(",")

    with pytest.raises(ValueError, match="no complete data"):
        source._rows(Interrupted(), "basic")

    class Disconnected(Interrupted):
        per_page_count = "1"
        data = [_BASIC.splitlines()[1].split(",")]

        def next(self):
            return self.count == 0

    with pytest.raises(ValueError, match="full page"):
        source._rows(Disconnected(), "basic")


def test_real_worker_with_offline_sdk_fixture(tmp_path, monkeypatch):
    # Exercise the subprocess, noisy SDK login, cursor protocol, CSV cache and
    # requested industry date without accessing any live market data.
    sdk = tmp_path / "baostock.py"
    sdk.write_text(f"""
class Rows:
    error_code = "0"

    def __init__(self, csv):
        lines = csv.splitlines()
        self.fields = lines[0].split(",")
        self.pending = lines[1:]

    def next(self):
        return bool(self.pending)

    def get_row_data(self):
        return self.pending.pop(0).split(",")

def login():
    print("login success")
    return Rows("status")

def logout():
    print("logout success")
    return Rows("status")

def query_stock_industry(date):
    assert date == {_DAY!r}
    return Rows({_SECTORS!r})

def query_stock_basic():
    return Rows({_BASIC!r})
""", encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    result = source.fallback_basics(_DAY, tmp_path)
    assert result.ts_code.tolist() == ["600000.SH", "000001.SZ"]
    assert (tmp_path / "cn-sectors.csv").read_text(encoding="utf-8") == _SECTORS
    assert (tmp_path / "cn-basic.csv").read_text(encoding="utf-8") == _BASIC


def test_future_query_is_rejected_before_network_access(tmp_path):
    future = date.today() + timedelta(days=2)
    with pytest.raises(ValueError, match="future"):
        source.fallback_basics(future.isoformat(), tmp_path)
