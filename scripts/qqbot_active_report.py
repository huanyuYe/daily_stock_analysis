#!/usr/bin/env python3
"""Deliver scheduled stock reports through the selected channel."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src import scheduled_telegram

# Older scheduled jobs import these names from this entry point.
_scheduled_channel = scheduled_telegram.scheduled_channel
_telegram_target = scheduled_telegram._telegram_target
_scheduled_telegram_target = scheduled_telegram._scheduled_telegram_target
_telegram_scope = scheduled_telegram.telegram_scope
_telegram_receipt = scheduled_telegram._telegram_receipt
_push_telegram_report = scheduled_telegram.send_telegram_report
send_telegram_photo = scheduled_telegram.send_telegram_photo
telegram_delivery_scope = scheduled_telegram.telegram_delivery_scope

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
    telegram = scheduled_telegram.ScheduledTelegram()
    content = report_path.read_text(encoding="utf-8")
    digests = parse_stock_digests(content)
    key = stock_delivery_key(report_path, content)
    history = telegram_stock_history(history_dir, telegram.target)
    reasons = history.detail_reasons(market, digests, delivery_key=key)
    messages = render_stock_messages(
        digests, reasons, report_name=report_path.name, report_label=report_label
    )
    message_ids: list[str] = []
    try:
        for message in messages:
            if message_ids:
                time.sleep(1.05)
            message_ids.append(str(telegram.send_html(message)))
    except (RuntimeError, ValueError) as exc:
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
