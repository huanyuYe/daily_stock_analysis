"""One-shot delivery to the configured private Telegram chat for scheduled jobs.

Callers own message rendering, history and idempotency. A network error after
a POST can leave the outcome uncertain, so this transport never retries.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import struct
import urllib.parse
from typing import Any


def scheduled_channel() -> str:
    channel = os.getenv("DSA_SCHEDULED_REPORT_CHANNEL", "qq").strip().lower()
    if channel not in ("qq", "telegram", "disabled"):
        raise RuntimeError("Unknown scheduled report channel")
    return channel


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


def _scheduled_telegram_target() -> tuple[str, str, dict[str, str]]:
    if scheduled_channel() != "telegram":
        raise RuntimeError("Telegram private delivery requires the scheduled Telegram channel")
    return _telegram_target()


def telegram_scope(target: dict[str, str]) -> str:
    destination = f"{target['chat_id']}:{target.get('message_thread_id', '')}"
    return hashlib.sha256(destination.encode()).hexdigest()[:16]


class ScheduledTelegram:
    """Bind one target for a whole delivery, including multi-page stock reports."""

    def __init__(self) -> None:
        self._token, self._chat, self._target = _scheduled_telegram_target()

    @property
    def target(self) -> dict[str, str]:
        return self._target.copy()

    @property
    def scope(self) -> str:
        return telegram_scope(self._target)

    def _send_text(self, text: str, **options: str) -> int:
        body = urllib.parse.urlencode({
            **self._target, "text": text, "link_preview_options": '{"is_disabled":true}', **options,
        }).encode()
        result = _telegram_receipt(
            self._token, self._chat, "sendMessage", body, "application/x-www-form-urlencoded"
        )
        return result["message_id"]

    def send_html(self, text: str, *, reply_to: int | None = None) -> int:
        """Send one pre-escaped HTML message. Never split a link or fall back to an attachment."""
        if not text.strip() or len(text.encode("utf-16-le")) > 4096 * 2:
            raise ValueError("Telegram HTML must contain 1 to 4096 UTF-16 units")
        options = {"parse_mode": "HTML"}
        if reply_to is not None:
            if type(reply_to) is not int or reply_to <= 0:
                raise ValueError("Telegram reply_to must be a positive integer")
            options["reply_parameters"] = json.dumps({
                "message_id": reply_to, "allow_sending_without_reply": True,
            })
        return self._send_text(text, **options)

    def send_report(self, content: str) -> dict[str, Any]:
        """Keep a long non-stock report intact in one UTF-8 document."""
        if not content.strip():
            raise ValueError("Cannot deliver an empty report")

        utf16 = content.encode("utf-16-le")
        receipt = {"success": True, "channel": "telegram", "parts": 1, "characters": len(content)}
        if len(utf16) <= 4096 * 2:
            return {**receipt, "method": "sendMessage", "message_ids": [str(self._send_text(content))]}

        from urllib3.filepost import encode_multipart_formdata

        data = content.encode("utf-8")
        body, media_type = encode_multipart_formdata({
            **self._target,
            "caption": utf16[:1000 * 2].decode("utf-16-le", errors="ignore") + "…",
            "document": ("DSA-report.md", data, "text/markdown"),
        })
        result = _telegram_receipt(self._token, self._chat, "sendDocument", body, media_type)
        document = result.get("document")
        if not isinstance(document, dict) or not document.get("file_id"):
            raise RuntimeError("Telegram scheduled delivery missing document receipt")
        size = document.get("file_size")
        if size is not None:
            if size != len(data):
                raise RuntimeError("Telegram scheduled delivery returned an unexpected document size")
            receipt["document_bytes"] = size
        return {**receipt, "method": "sendDocument", "message_ids": [str(result["message_id"])]}

    def send_photo(self, photo: bytes, caption: str) -> dict[str, Any]:
        """Upload one inline PNG with a plain caption. Never retry an unconfirmed send."""
        from urllib3.filepost import encode_multipart_formdata

        if not caption.strip() or len(caption.encode("utf-16-le")) > 1024 * 2:
            raise ValueError("Telegram caption must contain 1 to 1024 UTF-16 units")
        if (len(photo) < 33 or len(photo) > 10 * 1024 * 1024
                or not photo.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")):
            raise ValueError("Expected a PNG photo up to 10 MB")
        width, height = struct.unpack_from(">II", photo, 16)
        if not min(width, height) or width + height > 10000 or max(width, height) > 20 * min(width, height):
            raise ValueError("Photo dimensions exceed Telegram limits")

        body, media_type = encode_multipart_formdata({
            **self._target, "caption": caption, "photo": ("research.png", photo, "image/png"),
        })
        result = _telegram_receipt(self._token, self._chat, "sendPhoto", body, media_type)
        sizes = result.get("photo")
        if not isinstance(sizes, list) or not any(
            isinstance(size, dict) and isinstance(size.get("file_id"), str) and size["file_id"].strip()
            for size in sizes
        ):
            raise RuntimeError("Telegram scheduled delivery missing photo receipt")
        return {"success": True, "channel": "telegram", "method": "sendPhoto",
                "message_ids": [str(result["message_id"])], "parts": 1}


def telegram_delivery_scope() -> str:
    """Return the private destination's existing history namespace without opening a ledger."""
    return ScheduledTelegram().scope


def send_telegram_html(text: str, *, reply_to: int | None = None) -> int:
    """Return the confirmed message ID, optionally replying to a previous item in this chat."""
    return ScheduledTelegram().send_html(text, reply_to=reply_to)


def send_telegram_report(content: str) -> dict[str, Any]:
    return ScheduledTelegram().send_report(content)


def send_telegram_photo(photo: bytes, caption: str) -> dict[str, Any]:
    return ScheduledTelegram().send_photo(photo, caption)
