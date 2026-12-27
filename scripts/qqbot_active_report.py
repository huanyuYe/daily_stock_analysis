#!/usr/bin/env python3
"""Deliver scheduled stock reports through the selected channel."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import urllib.parse
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

try:
    from scripts.qqbot_passive_report import (
        DEFAULT_MAX_CHARS,
        DEFAULT_RETENTION_DAYS,
        build_qq_summary,
        find_latest_report,
        parse_stock_digests,
    )
    from scripts.telegram_stock_history import StockPushHistory
    from scripts.telegram_stock_message import render_stock_messages
except ModuleNotFoundError:
    from qqbot_passive_report import (
        DEFAULT_MAX_CHARS,
        DEFAULT_RETENTION_DAYS,
        build_qq_summary,
        find_latest_report,
        parse_stock_digests,
    )
    from telegram_stock_history import StockPushHistory
    from telegram_stock_message import render_stock_messages


TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
API_BASE = "https://api.sgroup.qq.com"
MAX_MESSAGE_CHARS = 3900
MAX_REPORT_PARTS = 5


def _post_json(
    url: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    encoded = json.dumps(body, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=encoded,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        payload = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"QQ API HTTP {exc.code}: {payload[:500]}"
        ) from exc
    result = json.loads(payload)
    if not isinstance(result, dict):
        raise RuntimeError("QQ API returned a non-object response")
    return result


def get_access_token(app_id: str, client_secret: str) -> str:
    result = _post_json(
        TOKEN_URL,
        {"appId": app_id, "clientSecret": client_secret},
    )
    token = result.get("access_token")
    if not isinstance(token, str) or not token:
        raise RuntimeError(f"QQ token response missing access_token: {result}")
    return token


def split_message(content: str) -> list[str]:
    """Split at paragraph boundaries while retaining every character."""
    chunks: list[str] = []
    current = ""
    for paragraph in content.split("\n\n"):
        candidate = paragraph if not current else f"{current}\n\n{paragraph}"
        if len(candidate) <= MAX_MESSAGE_CHARS:
            current = candidate
            continue
        if current:
            chunks.append(current)
            current = ""
        while len(paragraph) > MAX_MESSAGE_CHARS:
            chunks.append(paragraph[:MAX_MESSAGE_CHARS])
            paragraph = paragraph[MAX_MESSAGE_CHARS:]
        current = paragraph
    if current:
        chunks.append(current)
    if len(chunks) > MAX_REPORT_PARTS:
        raise RuntimeError(
            f"report requires {len(chunks)} QQ messages; limit is {MAX_REPORT_PARTS}"
        )
    return chunks


def send_group_message(
    group_openid: str,
    content: str,
    *,
    token: str,
    msg_seq: int,
) -> dict[str, Any]:
    return _post_json(
        f"{API_BASE}/v2/groups/{group_openid}/messages",
        {
            "content": content,
            "msg_type": 0,
            "msg_seq": msg_seq,
        },
        headers={"Authorization": f"QQBot {token}"},
    )


def _telegram_target() -> tuple[str, str, dict[str, str]]:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat.isascii() or not chat.isdigit() or int(chat) <= 0:
        raise RuntimeError("Telegram scheduled delivery requires a bot token and a numeric private chat ID")
    params = {"chat_id": chat}
    topic = os.getenv("TELEGRAM_MESSAGE_THREAD_ID", "").strip()
    if topic:
        params["message_thread_id"] = topic
    return token, chat, params


def _telegram_receipt(
    token: str, chat: str, method: str, body: bytes, media_type: str
) -> dict[str, Any]:
    connection = http.client.HTTPSConnection("api.telegram.org", timeout=30)
    try:
        # A network failure after writing the request has an ambiguous outcome.
        connection.request("POST", f"/bot{token}/{method}", body=body,
                           headers={"Content-Type": media_type})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Telegram scheduled delivery rejected (HTTP {response.status})")
        reply = json.loads(response.read())
    except (OSError, ValueError, http.client.HTTPException):
        raise RuntimeError("Telegram scheduled delivery could not verify receipt") from None
    finally:
        connection.close()
    result = reply.get("result") if isinstance(reply, dict) and reply.get("ok") is True else None
    if not isinstance(result, dict):
        raise RuntimeError("Telegram scheduled delivery missing message receipt")
    message_id = result.get("message_id")
    target = result.get("chat") or {}
    if (not isinstance(target, dict) or str(target.get("id")) != chat
            or target.get("type") != "private" or type(message_id) is not int or message_id <= 0):
        raise RuntimeError("Telegram scheduled delivery returned an unexpected receipt")
    return result


def _push_telegram_report(content: str) -> dict[str, Any]:
    """Deliver a non-stock message through the scheduled private chat."""
    token, chat, params = _telegram_target()
    if not content.strip():
        raise ValueError("Cannot deliver an empty report")

    # Telegram counts message text in UTF-16 code units. Preserve the full
    # original report in one attachment when a message would need splitting.
    utf16 = content.encode("utf-16-le")
    if len(utf16) <= 4096 * 2:
        method = "sendMessage"
        params["text"] = content
        params["link_preview_options"] = '{"is_disabled":true}'
        body = urllib.parse.urlencode(params).encode()
        media_type = "application/x-www-form-urlencoded"
    else:
        from urllib3.filepost import encode_multipart_formdata

        method = "sendDocument"
        params["caption"] = utf16[:1000 * 2].decode("utf-16-le", errors="ignore") + "…"
        body, media_type = encode_multipart_formdata({
            **params,
            "document": ("DSA-report.md", content.encode("utf-8"), "text/markdown"),
        })
    result = _telegram_receipt(token, chat, method, body, media_type)
    receipt = {"success": True, "channel": "telegram", "parts": 1, "characters": len(content),
               "method": method, "message_ids": [str(result["message_id"])]}
    if method == "sendDocument":
        document = result.get("document")
        if not isinstance(document, dict) or not document.get("file_id"):
            raise RuntimeError("Telegram scheduled delivery missing document receipt")
        size = document.get("file_size")
        if size is not None:
            if size != len(content.encode("utf-8")):
                raise RuntimeError("Telegram scheduled delivery returned an unexpected document size")
            receipt["document_bytes"] = size
    return receipt


def _scheduled_channel() -> str:
    channel = os.getenv("DSA_SCHEDULED_REPORT_CHANNEL", "qq").strip().lower()
    if channel not in ("qq", "telegram", "disabled"):
        raise RuntimeError("Unknown scheduled report channel")
    return channel


def _scheduled_telegram_target() -> tuple[str, str, dict[str, str]]:
    if _scheduled_channel() != "telegram":
        raise RuntimeError("Telegram private delivery requires the scheduled Telegram channel")
    return _telegram_target()


def _telegram_scope(target: dict[str, str]) -> str:
    destination = f"{target['chat_id']}:{target.get('message_thread_id', '')}"
    return hashlib.sha256(destination.encode()).hexdigest()[:16]


def telegram_delivery_scope() -> str:
    """Return the private destination's existing history namespace without opening a ledger."""
    _, _, target = _scheduled_telegram_target()
    return _telegram_scope(target)


def send_telegram_photo(photo: bytes, caption: str) -> dict[str, Any]:
    """Upload one inline PNG with a plain caption. Never retry an unconfirmed send."""
    from urllib3.filepost import encode_multipart_formdata

    token, chat, target = _scheduled_telegram_target()
    if not caption.strip() or len(caption.encode("utf-16-le")) > 1024 * 2:
        raise ValueError("Telegram caption must contain 1 to 1024 UTF-16 units")
    if (len(photo) < 33 or len(photo) > 10 * 1024 * 1024
            or not photo.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")):
        raise ValueError("Expected a PNG photo up to 10 MB")
    width, height = struct.unpack_from(">II", photo, 16)
    if not min(width, height) or width + height > 10000 or max(width, height) > 20 * min(width, height):
        raise ValueError("Photo dimensions exceed Telegram limits")

    body, media_type = encode_multipart_formdata({
        **target, "caption": caption, "photo": ("research.png", photo, "image/png"),
    })
    result = _telegram_receipt(token, chat, "sendPhoto", body, media_type)
    sizes = result.get("photo")
    if not isinstance(sizes, list) or not any(
        isinstance(size, dict) and isinstance(size.get("file_id"), str) and size["file_id"].strip()
        for size in sizes
    ):
        raise RuntimeError("Telegram scheduled delivery missing photo receipt")
    return {"success": True, "channel": "telegram", "method": "sendPhoto",
            "message_ids": [str(result["message_id"])], "parts": 1}


class TelegramStockDeliveryError(RuntimeError):
    def __init__(self, message: str, message_ids: list[str]) -> None:
        super().__init__(message)
        self.message_ids = message_ids


def telegram_stock_history(history_dir: Path, target: dict[str, str]) -> StockPushHistory:
    scope = _telegram_scope(target)
    return StockPushHistory(history_dir / f".telegram-stock-history-{scope}.sqlite3")


def stock_delivery_key(report_path: Path, content: str) -> str:
    identity = f"{report_path.stat().st_mtime_ns}\0{content}"
    return hashlib.sha256(identity.encode()).hexdigest()


def _push_telegram_stock_report(
    report_path: Path, *, market: str, history_dir: Path, report_label: str | None
) -> dict[str, Any]:
    token, chat, target = _telegram_target()
    content = report_path.read_text(encoding="utf-8")
    digests = parse_stock_digests(content)
    key = stock_delivery_key(report_path, content)
    history = telegram_stock_history(history_dir, target)
    reasons = history.detail_reasons(market, digests, delivery_key=key)
    messages = render_stock_messages(
        digests, reasons, report_name=report_path.name, report_label=report_label
    )
    message_ids: list[str] = []
    try:
        for message in messages:
            if message_ids:
                time.sleep(1.05)
            body = urllib.parse.urlencode({
                **target, "text": message, "parse_mode": "HTML",
                "link_preview_options": '{"is_disabled":true}',
            }).encode()
            receipt = _telegram_receipt(
                token, chat, "sendMessage", body, "application/x-www-form-urlencoded"
            )
            message_ids.append(str(receipt["message_id"]))
    except RuntimeError as exc:
        raise TelegramStockDeliveryError(str(exc), message_ids) from exc
    try:
        history.record_delivery(market, key, digests)
    except Exception:
        raise TelegramStockDeliveryError(
            "Telegram accepted the stock report but the push history could not be saved", message_ids
        ) from None
    return {
        "success": True, "channel": "telegram", "method": "sendMessage",
        "parts": len(messages), "characters": sum(map(len, messages)), "message_ids": message_ids,
        "summary_count": len(digests), "detail_count": len(reasons),
    }


def build_scheduled_report(report_path: Path, *, qq_heading: str = "", channel: str | None = None) -> str:
    if (channel or _scheduled_channel()) == "qq":
        return qq_heading + build_qq_summary(report_path, max_chars=DEFAULT_MAX_CHARS)
    return report_path.read_bytes().decode("utf-8")


def push_scheduled_stock_report(
    report_path: Path,
    *,
    market: str,
    history_dir: Path,
    report_label: str | None = None,
    qq_heading: str = "",
    pusher: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    channel = _scheduled_channel()
    if channel == "telegram" and pusher is None:
        return _push_telegram_stock_report(
            report_path, market=market, history_dir=history_dir, report_label=report_label
        )
    return (pusher or push_content)(
        build_scheduled_report(report_path, qq_heading=qq_heading, channel=channel)
    )


def push_content(content: str) -> dict[str, Any]:
    channel = _scheduled_channel()
    if channel == "disabled":
        return {"success": False, "status": "skipped", "reason": "delivery_disabled",
                "channel": "disabled", "parts": 0, "characters": len(content), "message_ids": []}
    if channel == "telegram":
        return _push_telegram_report(content)
    app_id = os.environ["QQ_APP_ID"].strip()
    client_secret = os.environ["QQ_CLIENT_SECRET"].strip()
    group_openid = os.environ["QQBOT_GROUP_OPENID"].strip()
    token = get_access_token(app_id, client_secret)
    chunks = split_message(content)
    message_ids: list[str] = []
    for index, chunk in enumerate(chunks, start=1):
        result = send_group_message(
            group_openid,
            chunk,
            token=token,
            msg_seq=index,
        )
        message_ids.append(str(result.get("id", "")))
        if index < len(chunks):
            time.sleep(1)
    return {
        "success": True,
        "parts": len(chunks),
        "characters": len(content),
        "message_ids": message_ids,
    }


def build_latest_report(reports_dir: Path) -> str:
    latest = find_latest_report(
        reports_dir,
        retention_days=DEFAULT_RETENTION_DAYS,
    )
    if latest is None:
        raise RuntimeError("no report from the last 7 days is available")
    return build_scheduled_report(latest, channel=_scheduled_channel())


def parse_args() -> argparse.Namespace:
    project_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("test", "report"))
    parser.add_argument(
        "--reports-dir",
        type=Path,
        default=project_root / "reports",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.action == "test":
        content = (
            "QQBot 主动推送权限测试\n"
            "权限验证成功；系统将在 10 分钟后推送最新 A 股分析报告。"
        )
        delivery = push_content(content)
    else:
        latest = find_latest_report(args.reports_dir, retention_days=DEFAULT_RETENTION_DAYS)
        if latest is None:
            raise RuntimeError("no report from the last 7 days is available")
        delivery = push_scheduled_stock_report(
            latest, market="cn", history_dir=args.reports_dir, report_label="A 股"
        )
    print(json.dumps(delivery, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
