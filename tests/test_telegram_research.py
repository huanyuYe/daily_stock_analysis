"""Offline tests for chart fidelity, preview and delivery isolation."""

from datetime import datetime
from io import BytesIO
from unittest.mock import Mock
import json
import subprocess
import sys

from PIL import Image, ImageFont
import pytest

from scripts import push_stock_research as push
from src.services import research_telegram as chart


NOW = datetime.fromisoformat("2026-12-26T18:50:00+08:00")


def test_preview_entry_does_not_import_other_commands_or_data_providers():
    subprocess.run(
        [sys.executable, "-c",
         "import sys, scripts.push_stock_research; "
         "assert not {'data_provider', 'scripts.sync_stock_research', 'scripts.qqbot_active_report', "
         "'src.services.research_market', 'src.config'} & sys.modules.keys()"],
        check=True,
    )


@pytest.fixture
def snapshot():
    dates = {"cn": "2026-12-25", "hk": "2026-12-24", "us": "2026-12-24"}
    rotation = {}
    for key, end in dates.items():
        curve = [
            dict(entry_day="2026-12-01", day="2026-12-07", strategy=1.5, matched=-1.5),
            dict(entry_day="2026-12-18", day=end, strategy=3., matched=2.),
        ]
        rotation[key] = dict(curve=curve, n=2, gaps=[{"day": "2026-12-07"}], missing=1,
                             strategy=3., matched=2., random=-17., drawdown=-5.)
    return dict(
        generated="2026-12-26T18:30:00+08:00", dates=dates, cost=10, rotation=rotation,
        assets=[dict(code="HK00001", market="hk", scope="watch", day=dates["hk"],
                     last_observed="2026-12-10", fresh=True, ma5=3., ma10=2., ma20=None)],
        picks=[dict(market="hk", code="HK00002", bucket="同业对照", day=dates["hk"])],
        columns=["status", "action", "code"], actions=[["missing", "buy", "PRIVATE"], ["ok", "sell", "PRIVATE"]],
    )


def test_gaps_at_previous_exit_are_not_interpolated(snapshot):
    curve = snapshot["rotation"]["cn"]["curve"]
    sections = list(chart._segments(curve, {"2026-12-07"}, "matched"))
    assert sections == [[("2026-12-01", 0.), ("2026-12-07", -1.5)],
                        [("2026-12-18", -1.5), ("2026-12-25", 2.)]]


def test_aggregate_caption_uses_matched_wealth_and_valid_actions(snapshot):
    text = chart._caption(snapshot, True)
    assert text.startswith("【测试】") and "领先同仓位随机组合 1.00" in text
    assert "买入 0" in text and "卖出 1" in text and "均线齐全 0 只" in text
    assert "12/10" in text and "00002" in text
    assert not any(x in text for x in ("00001", "PRIVATE", "None"))
    assert not chart._caption(snapshot, False).startswith("【测试】")
    assert len(text.encode("utf-16-le")) <= 2048


def test_preview_renders_published_html_without_contacting_telegram(tmp_path, snapshot, monkeypatch, capsys):
    from src.services.research_dashboard import as_html

    # CI images may lack a CJK font. Still exercise the complete PNG drawing path.
    try:
        chart._font(34, "cn")
        chart._font(30, "num")
        chart._font(44, "bold")
    except RuntimeError:
        monkeypatch.setattr(chart, "_font", lambda size, face: ImageFont.load_default(size=size))
    snapshot["rotation"]["us"].update(curve=[], n=0, strategy=None, matched=None, drawdown=None)
    template = '<!doctype html><html><script id="payload" type="application/json">__RESEARCH_JSON__</script></html>'
    html = tmp_path / "index.html"
    html.write_text(as_html(template, snapshot), encoding="utf-8")
    image = tmp_path / "preview.png"
    monkeypatch.setattr(sys, "argv", ["push", "--snapshot", str(html), "--preview", str(image)])
    monkeypatch.setattr(push, "send_telegram_photo", lambda *_: pytest.fail("Unexpected send"))
    push.main()
    assert "【测试】" in capsys.readouterr().out
    with Image.open(BytesIO(image.read_bytes())) as photo:
        assert photo.format == "PNG" and photo.height > photo.width >= 1000
        assert photo.getcolors(100) is None
    assert not (tmp_path / "telegram").exists()


def test_invalid_curves_or_candidates_cannot_be_sent(snapshot):
    row = snapshot["rotation"]["hk"]["curve"][-1]
    row["matched"] = 9.
    with pytest.raises(ValueError, match="disagree"):
        chart.render_research_photo(snapshot)
    row["matched"] = float("nan")
    with pytest.raises(ValueError, match="finite"):
        chart.render_research_photo(snapshot)
    row["matched"] = 2.
    snapshot["picks"][0]["code"] = "HK00001"
    with pytest.raises(ValueError, match="candidate"):
        chart.render_research_photo(snapshot)


@pytest.fixture
def sender(monkeypatch):
    mock = Mock(return_value={"success": True, "message_ids": ["42"]})
    monkeypatch.setattr(push, "send_telegram_photo", mock)
    monkeypatch.setattr(push, "telegram_delivery_scope", lambda: "private")
    return mock


def test_declared_test_does_not_consume_production_slot(snapshot, sender, tmp_path, monkeypatch):
    push.deliver(snapshot, b"png", "【测试】研究", tmp_path, test=True, now=NOW)
    assert not list(tmp_path.iterdir())
    push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)
    snapshot["generated"] = NOW.isoformat()
    assert push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)["status"] == "already_delivered"
    assert sender.call_count == 2
    path, = tmp_path.rglob("*.json")
    assert json.loads(path.read_text())["message_ids"] == ["42"]
    monkeypatch.setattr(push, "telegram_delivery_scope", lambda: "another")
    push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)
    assert sender.call_count == 3


def test_unconfirmed_formal_send_is_not_retried(snapshot, sender, tmp_path):
    sender.side_effect = RuntimeError("no receipt")
    with pytest.raises(RuntimeError, match="no receipt"):
        push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)
    with pytest.raises(RuntimeError, match="pending"):
        push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)
    sender.assert_called_once()


def test_stale_session_or_missing_test_label_is_blocked(snapshot, sender, tmp_path):
    with pytest.raises(ValueError, match="label"):
        push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW, test=True)
    snapshot["dates"]["cn"] = "2026-12-24"
    with pytest.raises(ValueError, match="latest"):
        push.deliver(snapshot, b"png", "研究", tmp_path, now=NOW)
    sender.assert_not_called()
    assert not list(tmp_path.iterdir())
