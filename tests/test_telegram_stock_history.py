from dataclasses import fields
import stat

import pytest

from scripts.qqbot_passive_report import StockDigest
from scripts.telegram_stock_history import StockPushHistory


def _digest(code="TSM", score="60", action="观望", trend="震荡"):
    values = dict.fromkeys((field.name for field in fields(StockDigest)), "")
    values.update(code=code, score=score, action=action, trend=trend)
    return StockDigest(**values)


def _seed(history, entries):
    for index, stocks in enumerate(entries):
        history.record_delivery("us", f"prior-{index}", stocks)


def test_stable_passive_stock_uses_its_own_three_previous_successes(tmp_path):
    path = tmp_path / "history.sqlite3"
    history = StockPushHistory(path)
    assert history.detail_reasons("us", [_digest()]) == {"TSM": "历史推送不足 3 次"}
    assert not path.exists()
    _seed(history, [[_digest()], [_digest("NVDA")], [_digest()], [_digest()]])

    reopened = StockPushHistory(path)
    assert reopened.detail_reasons("us", [_digest(), _digest("NVDA")]) == {
        "NVDA": "历史推送不足 3 次"
    }
    assert reopened.detail_reasons("hk", [_digest()]) == {"TSM": "历史推送不足 3 次"}
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize(
    ("score", "should_send_card"),
    [("65.99", False), ("66", True), ("54.01", False), ("54", True)],
)
def test_score_change_is_relative_to_any_of_three_baselines(tmp_path, score, should_send_card):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    latest_score = "61" if float(score) >= 60 else "59"
    _seed(history, [[_digest()], [_digest(score=latest_score)], [_digest(score=latest_score)]])
    expected = {"TSM": "评分变化达到 10%"} if should_send_card else {}
    assert history.detail_reasons("us", [_digest(score=score)]) == expected


def test_only_the_three_most_recent_observations_are_used(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest(score="80")], [_digest()], [_digest()], [_digest()]])
    assert history.detail_reasons("us", [_digest()]) == {}


@pytest.mark.parametrize("action", ["买入", "加仓", "减仓", "卖出", "回避", "预警"])
def test_clear_actions_and_risk_signals_always_send_a_card(tmp_path, action):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest(action=action)]] * 3)
    assert history.detail_reasons("us", [_digest(action=action)]) == {
        "TSM": "明确操作或风险信号"
    }


def test_action_and_trend_changes_remain_visible_at_the_same_score(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest(action="卖出"), _digest("NVDA", trend="看空")]] * 3)
    assert history.detail_reasons("us", [_digest(), _digest("NVDA")]) == {
        "TSM": "操作建议变化",
        "NVDA": "趋势判断变化",
    }


def test_equivalent_labels_and_zero_baselines(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest(score="0 / 100", action="Hold", trend="Range-Bound")]] * 3)
    assert history.detail_reasons("us", [_digest(score="0%", action="持有")]) == {}
    assert history.detail_reasons("us", [_digest(score="1", action="持有")]) == {
        "TSM": "评分变化达到 10%"
    }


def test_missing_or_unrecognized_summary_fields_keep_the_card(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest()]] * 3)
    for current in (_digest(score="无法评分"), _digest(action="?")):
        assert history.detail_reasons("us", [current]) == {"TSM": "摘要或评分缺项"}


def test_consistently_unavailable_trend_can_be_quiet_but_a_transition_is_visible(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    mixed = [_digest(trend=""), _digest("NVDA")]
    _seed(history, [mixed] * 3)
    assert history.detail_reasons("us", [_digest(trend="未提供"), _digest("NVDA")]) == {}
    assert history.detail_reasons("us", [_digest(), _digest("NVDA", trend="")]) == {
        "TSM": "趋势判断变化",
        "NVDA": "趋势判断变化",
    }


def test_new_trend_labels_are_compared_as_summary_fields(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    _seed(history, [[_digest(trend="缓慢下行")]] * 3)
    assert history.detail_reasons("us", [_digest(trend="缓慢下行")]) == {}
    assert history.detail_reasons("us", [_digest(trend="快速下行")]) == {"TSM": "趋势判断变化"}


def test_duplicate_delivery_is_idempotent_and_replay_uses_earlier_baselines(tmp_path):
    history = StockPushHistory(tmp_path / "history.sqlite3")
    current = [_digest()]
    _seed(history, [current] * 2)
    history.record_delivery("us", "current", current)
    history.record_delivery("us", "current", [_digest(score="90")])
    history.record_delivery("us", "later", [_digest(score="90")])
    assert history.detail_reasons("us", [_digest(score="90")]) == {
        "TSM": "评分变化达到 10%"
    }
    assert history.detail_reasons("us", current, delivery_key="current") == {
        "TSM": "历史推送不足 3 次"
    }
