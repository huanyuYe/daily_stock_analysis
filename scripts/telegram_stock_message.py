"""Render compact Telegram HTML from archived stock report digests."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from html import escape
from unicodedata import category, east_asian_width

from scripts.qqbot_passive_report import StockDigest


# Leave room below Telegram's 4096-character limit, even before HTML parsing.
_MAX_UNITS = 3800
_ROWS_PER_PAGE = 25
_CARDS_PER_PAGE = 4
_CARD_SEPARATOR = "\n\n────────────\n\n"
_EMOJI = re.compile(r"[\u2600-\u27bf\ufe0e\ufe0f\U0001f000-\U0001faff]")
_MISSING = {"", "-", "—", "未提供", "暂无", "无", "N/A", "None"}


def _text(value: str) -> str:
    value = _EMOJI.sub("", value)
    return " ".join("".join(ch for ch in value if ch.isspace() or category(ch) not in {"Cc", "Cf"}).split())


def _cell_width(ch: str) -> int:
    if category(ch) in {"Mn", "Me"}:
        return 0
    return 2 if east_asian_width(ch) in {"F", "W"} else 1


def _cell(value: str, width: int) -> str:
    value = _text(value).replace("│", "|")[: width * 2]
    used = sum(map(_cell_width, value))
    if used <= width:
        return value + " " * (width - used)

    result = []
    used = 0
    for ch in value:
        step = _cell_width(ch)
        if used + step >= width:
            break
        result.append(ch)
        used += step
    return "".join(result) + "…" + " " * (width - used - 1)


def _short(value: str, limit: int) -> str:
    value = _text(value)
    if value in _MISSING:
        return ""
    if len(value) <= limit:
        return value
    excerpt = value[: limit - 1]
    stop = max(excerpt.rfind(mark) for mark in "。；！？｜")
    if stop >= limit * 2 // 3:
        return excerpt[: stop + 1]
    return excerpt.rstrip("，、： ") + "…"


def _html(value: str) -> str:
    return escape(value, quote=False)


def _size(value: str) -> int:
    return len(value.encode("utf-16-le")) // 2


def _report_title(report_name: str, report_label: str | None) -> str:
    date = re.search(r"(?<!\d)(\d{4})-?(\d{2})-?(\d{2})(?!\d)", report_name)
    parts = [_short(report_label or "", 40) or "个股报告"]
    if date:
        parts.append("-".join(date.groups()))
    return _html(" · ".join(parts))


def _table_row(values: Sequence[str], widths: Sequence[int]) -> str:
    return " │ ".join(_cell(value, width) for value, width in zip(values, widths)).rstrip()


def _summary_messages(digests: Sequence[StockDigest], selected: set[str], title: str) -> list[str]:
    width = max(17, max(len(digest.code) + 1 for digest in digests))
    widths = (width, 6, 6, 6)
    header = _table_row(("标的", "评分", "动作", "趋势"), widths)
    rule = "─┼─".join("─" * value for value in widths)
    pages: list[list[str]] = [[]]
    used = 0
    for digest in digests:
        name = f"{digest.code}{'*' if digest.code in selected else ''} {digest.name}"
        row = _html(_table_row((name, digest.score or "—", digest.action or "—", digest.trend or "—"), widths))
        size = _size(row) + 1
        if len(pages[-1]) == _ROWS_PER_PAGE or used + size > _MAX_UNITS - 450:
            pages.append([])
            used = 0
        pages[-1].append(row)
        used += size

    messages = []
    details = f"{len(selected)} 只附详情（*）" if selected else "仅摘要"
    total = f"\n{len(digests)} 只 · {details}"
    for page, rows in enumerate(pages, start=1):
        page_hint = f" · {page}/{len(pages)}" if len(pages) > 1 else ""
        table = "\n".join((header, rule, *rows))
        messages.append(f"<b>{title} · 分析摘要{page_hint}</b>{total}\n<pre>{table}</pre>")
    return messages


def _card(digest: StockDigest) -> str:
    name = _short(digest.name, 34)
    heading = f"{name} ({digest.code})" if name else digest.code
    score = _short(digest.score, 10)
    status = " · ".join(
        value for value in (
            _short(digest.action, 14),
            f"评分 {score}" if score else "",
            _short(digest.trend, 14),
        ) if value
    )
    heading_html = f"<b>{_html(heading)}</b>"
    if status:
        heading_html += f"\n{_html(status)}"
    conclusion = _short(digest.conclusion, 100) or "本次报告未提供一句话结论"
    sections = [heading_html, f"<b>结论</b>\n{_html(conclusion)}"]

    technical = _short(digest.technical, 150)
    metrics, _, signals = technical.partition("；")
    metric_lines = re.split(r"，(?=(?:支撑位|压力位)\s)", metrics, maxsplit=1)
    evidence = [line.strip() for line in [*metric_lines, *signals.split("；")] if line.strip()]
    if quote := _short(digest.quote, 70):
        evidence.append(f"行情　{quote}")
    sections.append("<b>指标</b>\n" + _html("\n".join(evidence) or "行情与技术指标未提供"))
    if risk := _short(digest.risk, 85):
        sections.append(f"<b>限制</b>\n{_html(risk)}")

    latest = _short(digest.latest, 105)
    earnings = _short(digest.earnings, 80)
    news = [f"动态　{latest}"] if latest else []
    if earnings and earnings != latest:
        news.append(f"业绩　{earnings}")
    sections.append("<b>新闻</b>\n" + _html("\n".join(news) or "本次报告未提供新闻或公告"))
    return "\n\n".join(sections)


def _card_messages(cards: Sequence[str], title: str) -> list[str]:
    heading = f"<b>{title} · 重点标的</b>\n\n"
    messages = []
    current: list[str] = []
    for card in cards:
        message = heading + _CARD_SEPARATOR.join((*current, card))
        if current and (len(current) == _CARDS_PER_PAGE or _size(message) > _MAX_UNITS):
            messages.append(heading + _CARD_SEPARATOR.join(current))
            current = []
        current.append(card)
    if current:
        messages.append(heading + _CARD_SEPARATOR.join(current))
    return messages


def render_stock_messages(
    digests: Sequence[StockDigest],
    expanded_codes: Collection[str],
    *,
    report_name: str,
    report_label: str | None = None,
) -> list[str]:
    """Return ordered Telegram HTML messages with all summaries and selected cards."""
    if not digests:
        raise ValueError("Telegram 股票报告缺少摘要")
    title = _report_title(report_name, report_label)
    selected = {item.code for item in digests if item.code in expanded_codes}
    messages = _summary_messages(digests, selected, title)
    cards = [_card(item) for item in digests if item.code in selected]
    messages.extend(_card_messages(cards, title))
    if any(_size(message) > _MAX_UNITS for message in messages):
        raise ValueError("Telegram 股票报告分段超过发送长度")
    return messages
