from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import subprocess
from unittest.mock import Mock, patch
from urllib.parse import parse_qs

import pytest

from scripts.qqbot_active_report import (
    push_content, send_telegram_photo, telegram_delivery_scope, telegram_stock_history,
)


PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def env(channel="telegram"):
    return patch.dict(os.environ, {
        "DSA_SCHEDULED_REPORT_CHANNEL": channel,
        "TELEGRAM_BOT_TOKEN": "test-only",
        "TELEGRAM_CHAT_ID": "42",
    }, clear=True)


def receipt(message_id, *, document_bytes=None):
    res = Mock()
    res.status = 200
    result = {"message_id": message_id, "chat": {"id": 42, "type": "private"}}
    if document_bytes is not None:
        result["document"] = {"file_id": "test-file", "file_size": document_bytes}
    res.read.return_value = json.dumps({"ok": True, "result": result}).encode()
    return res


def success(client, *, document_bytes=None):
    res = receipt(7, document_bytes=document_bytes)
    client.return_value.getresponse.return_value = res
    return res


def test_text_private_receipt_and_no_qq_call():
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client, \
            patch("scripts.qqbot_active_report.get_access_token") as qq:
        success(client)
        result = push_content("早间消息 🐼")
        req = client.return_value.request
        assert req.call_args.args == ("POST", "/bottest-only/sendMessage")
        assert parse_qs(req.call_args.kwargs["body"].decode())["text"] == ["早间消息 🐼"]
        assert result["message_ids"] == ["7"] and result["parts"] == 1
        qq.assert_not_called()


@pytest.mark.parametrize("topic", ["", "18"])
def test_inline_photo_uses_private_history_scope_without_recording_delivery(topic, tmp_path):
    with env(), patch.dict(os.environ, {"TELEGRAM_MESSAGE_THREAD_ID": topic}), \
            patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        target = {"chat_id": "42", "message_thread_id": topic}
        scope = hashlib.sha256(f"42:{topic}".encode()).hexdigest()[:16]
        assert telegram_delivery_scope() == scope
        assert telegram_stock_history(tmp_path, target).path == tmp_path / f".telegram-stock-history-{scope}.sqlite3"
        response = success(client)
        reply = json.loads(response.read.return_value)
        reply["result"]["photo"] = [{"file_id": "test-photo"}]
        response.read.return_value = json.dumps(reply).encode()
        caption = "研究<&>\n" + "📈" * 509
        assert len(caption.encode("utf-16-le")) == 2048
        delivery = send_telegram_photo(PNG, caption)
        assert delivery == {"success": True, "channel": "telegram", "method": "sendPhoto",
                            "message_ids": ["7"], "parts": 1}
        request = client.return_value.request
        request.assert_called_once()
        assert request.call_args.args == ("POST", "/bottest-only/sendPhoto")
        assert request.call_args.kwargs["headers"]["Content-Type"].startswith("multipart/form-data; boundary=")
        body = request.call_args.kwargs["body"]
        assert b'name="photo"; filename="research.png"' in body and b"image/png" in body and PNG in body
        assert b'name="caption"' in body and caption.encode() in body and b"parse_mode" not in body
        assert b'name="chat_id"\r\n\r\n42' in body
        assert (b'name="message_thread_id"\r\n\r\n18' in body) == bool(topic)
        assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("channel,chat", [("disabled", "42"), ("qq", "42"), ("telegram", "-1"), ("telegram", "")])
def test_research_scope_and_photo_require_private_telegram(channel, chat):
    with env(channel), patch.dict(os.environ, {"TELEGRAM_CHAT_ID": chat}), \
            patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        with pytest.raises(RuntimeError):
            telegram_delivery_scope()
        with pytest.raises(RuntimeError):
            send_telegram_photo(PNG, "研究")
        client.assert_not_called()


def test_photo_validation_precedes_any_network_write():
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        for caption in ("  ", "📈" * 512 + "股"):
            with pytest.raises(ValueError, match="caption"):
                send_telegram_photo(PNG, caption)
        for photo in (b"", b"not a png" * 6, PNG + bytes(10 * 1024 * 1024)):
            with pytest.raises(ValueError, match="PNG"):
                send_telegram_photo(photo, "研究")
        for dims in [(0, 1), (5001, 5000), (1, 21)]:
            with pytest.raises(ValueError, match="dimensions"):
                send_telegram_photo(PNG[:16] + struct.pack(">II", *dims) + PNG[24:], "研究")
        client.assert_not_called()


@pytest.mark.parametrize("sizes", [None, [], [{"file_id": ""}], {"file_id": "not-a-list"}, [{}]])
def test_photo_requires_a_media_receipt(sizes):
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        response = success(client)
        reply = json.loads(response.read.return_value)
        reply["result"]["photo"] = sizes
        response.read.return_value = json.dumps(reply).encode()
        with pytest.raises(RuntimeError, match="photo receipt"):
            send_telegram_photo(PNG, "研究")
        client.return_value.request.assert_called_once()


def test_photo_does_not_retry_or_leak_a_failed_request():
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        client.return_value.getresponse.side_effect = TimeoutError(".../bottest-only/sendPhoto")
        with pytest.raises(RuntimeError, match="verify receipt") as exc:
            send_telegram_photo(PNG, "研究")
        assert "test-only" not in str(exc.value)
        client.return_value.request.assert_called_once()


def test_long_report_keeps_its_entire_utf8_payload_and_sends_once():
    content = "股📈" * 1400 + "结尾"
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        success(client, document_bytes=len(content.encode()))
        result = push_content(content)
        req = client.return_value.request
        req.assert_called_once()
        assert req.call_args.args[1].endswith("/sendDocument")
        assert content.encode() in req.call_args.kwargs["body"]
        assert result["success"]


@pytest.mark.parametrize("payload", [
    {"ok": False}, {"ok": True, "result": {}},
    {"ok": True, "result": {"message_id": 7, "chat": {"id": 43, "type": "private"}}},
    {"ok": True, "result": {"message_id": 7, "chat": {"id": 42, "type": "group"}}},
])
def test_unconfirmed_receipt_is_an_error(payload):
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        response = success(client)
        response.read.return_value = json.dumps(payload).encode()
        with pytest.raises(RuntimeError, match="receipt"):
            push_content("report")


def test_pending_receipt_does_not_leak_request_url_or_send_twice():
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        client.return_value.getresponse.side_effect = OSError(".../bottest-only/sendMessage")
        with pytest.raises(RuntimeError, match="verify receipt") as exc:
            push_content("report")
        assert "test-only" not in str(exc.value)
        client.return_value.request.assert_called_once()


def test_disabled_skips_delivery_and_missing_or_unknown_routing_fails_closed():
    with env("disabled"), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client, \
            patch("scripts.qqbot_active_report.get_access_token") as qq:
        status = push_content("report")
        assert status["status"] == "skipped" and status["success"] is False
        qq.assert_not_called()
        client.assert_not_called()
    with env(), patch.dict(os.environ, {"TELEGRAM_CHAT_ID": ""}), pytest.raises(RuntimeError):
        push_content("report")
    with env("unknown"), pytest.raises(RuntimeError):
        push_content("report")


@pytest.mark.parametrize("channel,expected", [("disabled", "skipped"), ("telegram", "delivered")])
def test_scheduled_market_manifest_describes_the_actual_delivery(tmp_path, channel, expected):
    from scripts.run_market_and_push_qq import parse_profile, run_and_push
    from tests.test_market_qq_schedule import _foreign_report

    output = tmp_path / "reports" / "us" / "postmarket"

    def generate(command, **_kwargs):
        output.mkdir(parents=True, exist_ok=True)
        (output / "report_20260731.md").write_text(_foreign_report("AAPL"), encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    with env(channel), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client, \
            patch("scripts.qqbot_active_report.time.sleep"):
        client.return_value.getresponse.side_effect = [receipt(7), receipt(8)]
        result = run_and_push(
            parse_profile("us-postmarket"), project_root=tmp_path, reports_dir=output, timeout_seconds=60,
            portfolio_loader=lambda: ["AAPL"], watchlist_loader=lambda: [],
            market_phase_loader=lambda _market: "postmarket", command_runner=generate,
        )
        delivery = json.loads((output / "report_20260731.run.json").read_text())["delivery"]
        assert result["success"] and delivery["status"] == expected and delivery["channel"] == channel
        if channel == "disabled":
            client.assert_not_called()
        else:
            assert delivery["message_ids"] == ["7", "8"]


@pytest.mark.parametrize("market,code", [("cn", "600519"), ("hk", "HK00700"), ("us", "AAPL")])
def test_scheduled_stock_messages_keep_full_archive_on_disk(tmp_path, market, code):
    from scripts import run_a_share_and_push_qq, run_market_and_push_qq
    from tests.test_market_qq_schedule import _foreign_report

    titles = {"cn": "A股", "hk": "港股", "us": "美股"}
    report = _foreign_report(code).replace("美股", titles[market])
    report += "\n" + "完整归档正文 " * 2500 + "\n尾部 🐼\n"
    output = tmp_path / "reports"

    def generate(command, **_kwargs):
        output.mkdir(exist_ok=True)
        (output / "report_20260731.md").write_bytes(report.encode("utf-8"))
        return subprocess.CompletedProcess(command, 0, "", "")

    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client, \
            patch("scripts.qqbot_active_report.time.sleep"):
        client.return_value.getresponse.side_effect = [receipt(7), receipt(8)]
        if market == "cn":
            run_a_share_and_push_qq.run_and_push(
                output, analysis_service="test.service", timeout_seconds=60, command_runner=generate,
            )
        else:
            run_market_and_push_qq.run_and_push(
                run_market_and_push_qq.parse_profile(f"{market}-premarket"),
                project_root=tmp_path, reports_dir=output, timeout_seconds=60,
                portfolio_loader=lambda: [], watchlist_loader=lambda: [code],
                market_phase_loader=lambda _: "premarket", command_runner=generate,
            )
        calls = client.return_value.request.call_args_list
        assert len(calls) == 2
        for call in calls:
            assert call.args == ("POST", "/bottest-only/sendMessage")
        payloads = [parse_qs(call.kwargs["body"].decode()) for call in calls]
        assert all(item["parse_mode"] == ["HTML"] for item in payloads)
        summary, detail = (item["text"][0] for item in payloads)
        assert "<pre>" in summary and code in summary
        assert code in detail and "等待常规交易时段确认" in detail
        assert "完整归档正文" not in summary + detail
        archive = (output / "cn" / "premarket" if market == "cn" else output) / "report_20260731.md"
        assert archive.read_bytes() == report.encode("utf-8")


@pytest.mark.parametrize("observed_size", [None, 1])
def test_long_report_requires_a_matching_document_receipt(observed_size):
    with env(), patch("scripts.qqbot_active_report.http.client.HTTPSConnection") as client:
        success(client, document_bytes=observed_size)
        with pytest.raises(RuntimeError, match="document"):
            push_content("x" * 5000)
        client.return_value.request.assert_called_once()
