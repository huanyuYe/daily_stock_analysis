"""Telegram HTML. A follow-up replies to its actual message in this private conversation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from html import escape
from itertools import groupby
import re

from .models import BEIJING
from .ranking import Story


@dataclass(frozen=True)
class Page:
    text: str
    stories: tuple[Story, ...]
    reply_to: int | None


def _clip(text: str, limit: int) -> str:
    text = re.sub(r"(?:https?://|www\.|@)\S+", "", text, flags=re.I).strip()
    return escape(text[:limit].rstrip() + ("…" if len(text) > limit else ""))


def _card(story: Story, edits: dict[str, tuple[str, str]]) -> str:
    a = story.article
    if a.urgent:
        tag = "额度动态"
        title, check = a.title, "以官方适用范围和个人账户页面为准。"
    else:
        tag = " · ".join(x for x in (story.tag, story.keyword) if x)
        title, check = edits.get(a.url, (a.title, story.check))
        if a.kind == "status":
            tag = "服务状态"
    stamp = (a.published.strftime("%m/%d") + " 原文仅有日期" if a.date_only
             else a.published.astimezone(BEIJING).strftime("%m/%d %H:%M"))
    source = f'<a href="{escape(a.url)}">{escape(a.source)}</a>'
    if a.kind == "codex_reset":
        source = f'<a href="{escape(a.url)}">X 原帖</a> · <a href="https://codex-reset.com/">codex-reset.com 转引</a>'
    if a.primary:
        source += " · 一手"
    info = [stamp, source]
    if story.previous:
        before = story.previous
        when = before.sent.astimezone(BEIJING).strftime("%m/%d")
        if before.article.url != a.url:
            info.append(f'<a href="{escape(before.article.url)}">{when} 前情</a>')
        else:
            info.append(f"{when} 前情见回复")
        tag = f"进展 · {tag}"
    return (f"<b>{escape(tag)}</b>　{_clip(title, 62)}\n"
            f"核验　{_clip(check, 46)}\n" + "  ·  ".join(info))


def render(stories: list[Story], edits: dict[str, tuple[str, str]], now: datetime, label: str,
           *, test: bool = False, health: str = "", budget: int = 9) -> list[Page]:
    if not 1 <= budget <= 9:
        raise ValueError("Invalid message budget")
    prefix = "【测试】" if test else ""
    when = now.astimezone(BEIJING).strftime("%m/%d %H:%M")
    header = f"<b>{prefix}{escape(label)}</b>　{when} 北京时间"
    if health:
        header += "\n" + escape(health)
    if not stories:
        return [Page(header + "\n\n本时段没有符合订阅条件的新进展。", (), None)]

    def reply(s):
        return s.previous.message_id if s.previous and not test else 0

    pages = []
    for mid, group in groupby(sorted(stories, key=reply), key=reply):
        text, current = header, []
        for story in group:
            card = "\n\n" + _card(story, edits)
            if current and len((text + card).encode("utf-16-le")) > 7900:
                pages.append(Page(text, tuple(current), mid or None))
                text, current = header, []
            text += card
            if len(text.encode("utf-16-le")) > 8192:
                raise ValueError("Oversize Telegram news card")
            current.append(story)
        pages.append(Page(text, tuple(current), mid or None))
    # Preserve each native reply whenever possible. If there is only one slot left,
    # defer excess reply groups rather than breaking the previous-message jumps.
    return pages[:budget]
