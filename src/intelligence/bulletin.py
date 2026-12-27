"""Compose a bulletin independently of the stock pipeline, delivery channel and scheduler."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from .messages import Page, render
from .models import Article, BEIJING, SourceResult
from .ranking import Previous, Subscriptions, select


def period(now: datetime) -> tuple[str, str]:
    local = now.astimezone(BEIJING)
    key, label = (("morning", "早报") if local.hour < 12 else
                  ("midday", "午报") if local.hour < 18 else ("evening", "晚报"))
    return f"{local.date()}-{key}", f"市场与 AI · {label}"


@dataclass(frozen=True)
class Bulletin:
    pages: list[Page]
    stats: dict


def compose(results: list[SourceResult], subscriptions: Subscriptions, history: list[Previous],
            now: datetime, *, flash: bool = False, test: bool = False, budget: int = 9,
            editor: Callable[[list[Article]], dict[str, tuple[str, str]]] | None = None) -> Bulletin:
    failures = {r.source: r.error for r in results if r.error}
    if not results or all(r.error for r in results):
        raise RuntimeError("No healthy intelligence sources")
    articles = [item for result in results if not result.error for item in result.items]
    stories = select(articles, subscriptions, history, now, flash=flash)
    # Quota announcements keep the original source qualification and do not use the model.
    batch = [s.article for s in stories if not s.article.urgent]
    edits, analysis = {}, "rules"
    if editor and batch:
        try:
            edits = editor(batch)
            analysis = "edited" if len(edits) == len(batch) else "partial" if edits else "rejected"
        except RuntimeError:
            analysis = "unavailable"
    stats = {"sources": len(results), "errors": failures, "articles": len(articles), "selected": len(stories),
             "updates": sum(bool(s.previous) for s in stories), "analysis": analysis, "edited": len(edits)}
    if flash and not stories:
        return Bulletin([], stats)
    label = "模型额度快讯" if flash else period(now)[1]
    health = f"部分来源未更新 · 可用 {len(results) - len(failures)}/{len(results)}" if failures else ""
    if analysis == "unavailable":
        health = (health + "\n" if health else "") + "中文提炼暂不可用，以下为原标题和核验要点。"
    pages = render(stories, edits, now, label, test=test, health=health, budget=budget)
    shown = [s for page in pages for s in page.stories]
    stats.update(selected=len(shown), updates=sum(bool(s.previous) for s in shown),
                 deferred=len(stories) - len(shown))
    return Bulletin(pages, stats)
