"""Rank public evidence, collapse repeats and find recent, source-linked developments."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

from .feeds import canonical_url, clean
from .text import safe_headline
from .models import Article, BEIJING


@dataclass(frozen=True)
class Subscriptions:
    tags: tuple[str, ...]
    limit: int
    max_age_hours: int
    keywords: dict[str, list[str]]
    exclude: list[str]
    focus: dict[str, str]

    @classmethod
    def load(cls, path: Path):
        obj = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(obj.get("tags"), list) or not all(isinstance(t, str) for t in obj["tags"]):
            raise ValueError("Expected subscription labels")
        tags = tuple(dict.fromkeys(obj.pop("tags")))
        cfg = cls(tags, **obj)
        if type(cfg.limit) is not int or type(cfg.max_age_hours) is not int:
            raise ValueError("Expected integer subscription limits")
        if not tags or not 1 <= cfg.limit <= 9 or not 1 <= cfg.max_age_hours <= 72:
            raise ValueError("Choose subscriptions, 1–9 stories and an age limit of 1–72 hours")
        if any(not tag.strip() or len(tag) > 24 for tag in (*tags, *cfg.keywords)):
            raise ValueError("Invalid tag")
        if any(not isinstance(words, list) or not all(isinstance(w, str) and w.strip() for w in words)
               for words in [*cfg.keywords.values(), cfg.exclude]):
            raise ValueError("Invalid keyword list")
        return cfg


@dataclass(frozen=True)
class Previous:
    article: Article
    sent: datetime
    message_id: int | None


@dataclass(frozen=True)
class Story:
    article: Article
    tag: str
    keyword: str
    check: str
    score: float
    previous: Previous | None = None


def _norm(text: str) -> str:
    return re.sub(r"[\W_]+", "", text.casefold())


def _matches(word: str, text: str) -> bool:
    if word.isascii():
        return bool(re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", text, re.I))
    return word.casefold() in text.casefold()


@lru_cache(maxsize=1500)
def _features(text: str) -> set[str]:
    text = text.casefold()
    words = set(re.findall(r"[a-z][a-z0-9.-]{2,}|\d+(?:\.\d+)+", text))
    words -= {"and", "for", "the", "from", "with", "new", "that", "will", "this", "has", "its"}
    for phrase in re.findall(r"[\u4e00-\u9fff]+", text):
        words.update(phrase[i:i + 2] for i in range(len(phrase) - 1))
    return words


def _overlap(left: str, right: str) -> float:
    a, b = _features(left), _features(right)
    return len(a & b) / len(a | b) if len(a & b) >= 3 else 0


def identity(article: Article) -> str:
    return article.event_id or article.url


def version(article: Article) -> str:
    # A moving feed timestamp or tracking query alone is not a new development.
    value = [identity(article), _norm(article.title), _norm(article.summary[:350])]
    return hashlib.sha256(json.dumps(value).encode()).hexdigest()


_CHANGE = re.compile(
    r"进展|修订|获批|回应|落地|恢复|澄清|延期|更新|取消|否认|生效|签约|量产|"
    r"resolved|update|rollout|approved|expands|delayed|launched|confirmed|cancelled", re.I
)
_CRYPTO = re.compile(r"比特币|以太|区块链|币圈|代币|稳定币|加密|链上|虚拟资产|数字资产|交易所|"
                     r"\b(?:btc|eth|crypto|bitcoin|ethereum|solana|defi|token|usdc|usdt|web3)\b", re.I)
_AI = re.compile(r"模型|智能体|推理|多模态|开源|人工智能|\b(?:AI|LLM|GPT|Claude|Gemini|Codex|model)\b", re.I)


def _relation(item: Article, old: Article) -> str:
    if identity(item) == identity(old):
        # A date-only changelog can gain new sections without a newer timestamp.
        same_day = item.date_only and old.date_only and item.published == old.published
        if (item.urgent and old.urgent) or (item.published <= old.published and not same_day):
            return "repeat"
        if item.urgent and not old.urgent:
            return "update"
        return "repeat" if version(item) == version(old) else "update"
    if item.urgent or old.urgent:
        same = _norm(item.title) == _norm(old.title) or _overlap(item.title, old.title) >= 0.8
        close = abs((item.published - old.published).total_seconds()) < 3 * 3600
        return "repeat" if item.urgent and old.urgent and same and close else ""
    if _norm(item.title) == _norm(old.title):
        return "repeat"
    overlap = _overlap(item.title, old.title)
    if overlap >= 0.48 and item.published > old.published:
        updates = set(_CHANGE.findall(item.title.lower())) - set(_CHANGE.findall(old.title.lower()))
        values = re.findall(r"\d+(?:\.\d+)?(?:%|亿元|亿美元|万股|基点)", item.title)
        if updates or any(v not in old.title for v in values):
            return "update"
    return "repeat" if overlap >= 0.86 else ""


def select(articles: list[Article], cfg: Subscriptions, history: list[Previous],
           now: datetime, *, flash: bool = False) -> list[Story]:
    """One pass for eligibility, then diversify markets and sources before filling spare slots."""
    today = now.astimezone(BEIJING).date()
    recent = sorted(history, key=lambda p: p.sent, reverse=True)
    ranked = []
    for raw in articles:
        if flash and not raw.urgent:
            continue
        age = (now - raw.published).total_seconds() / 3600
        max_age = min(24, cfg.max_age_hours) if raw.urgent else cfg.max_age_hours
        if not 0 <= age <= (1.5 if flash else max_age):
            continue
        item = replace(raw, url=canonical_url(raw.url), title=clean(raw.title)[:240],
                       summary=clean(raw.summary)[:600], source=clean(raw.source)[:48])
        if (not item.url or not safe_headline(item.title) or not item.source
                or any(_matches(w, item.title) for w in cfg.exclude)):
            continue
        topics = [k for k, words in cfg.keywords.items() if any(_matches(w, item.title) for w in words)]
        if "加密市场" in item.tags and not _CRYPTO.search(item.title + " " + item.summary[:100]):
            continue
        is_ai = bool({"中国模型", "美国模型", "AI前沿"}.intersection(item.tags + tuple(topics)) or _AI.search(item.title))
        if not is_ai or item.kind == "status":
            topics = [k for k in topics if k not in {"模型发布", "厂商活动"}]
        matching = [t for t in cfg.tags if t in item.tags or t in topics
                    or _matches(t, item.title + " " + item.summary[:200])]
        if not matching:
            continue
        tag = next((t for t in matching if t in topics),
                   next((t for t in item.tags if t in matching), matching[0]))
        if item.urgent and "运营动态" in matching:
            tag = "运营动态"
        elif "AI前沿" in matching and item.primary and "模型发布" not in topics:
            tag = "AI前沿"
        keyword = next((k for k in topics if k != tag), "")
        if tag == "加密市场" and keyword == "资金面":
            keyword = "流动性"
        previous = None
        for entry in recent:
            relation = _relation(item, entry.article)
            if relation == "repeat" or (relation and not entry.message_id):
                break
            if (relation == "update" and previous is None
                    and 0 <= (today - entry.sent.astimezone(BEIJING).date()).days <= 2):
                previous = entry
        else:
            if item.kind == "status" and not previous and age > 8:
                continue
            score = (100 * item.urgent + 12 * bool(previous) + 10 * item.primary + 5 * min(len(topics), 2)
                     + 2 * bool(item.summary) - age / 2 - 0.35 * cfg.tags.index(tag)
                     - 16 * (item.kind == "status" and not previous) - 4 * ("？" in item.title or "?" in item.title))
            if "模型发布" in topics and is_ai:
                score += 8
            check = cfg.focus.get(keyword) or cfg.focus.get(tag) or "核对原始披露、兑现时间与实际影响。"
            if item.kind == "status":
                check = "核对受影响的产品范围、持续时间和恢复公告。"
            ranked.append(Story(item, tag, keyword, check, score, previous))
    selected, counts, tags = [], Counter(), Counter()
    while ranked and len(selected) < cfg.limit:
        best = max(ranked, key=lambda x: (x.score - 26 * tags[x.tag] - 14 * counts[x.article.source],
                                          x.article.published, x.article.url))
        ranked.remove(best)
        if not best.article.urgent and (counts[best.article.source] >= 2 or tags[best.tag] >= 3):
            continue
        if any(_relation(best.article, x.article) or _relation(x.article, best.article) for x in selected):
            continue
        selected.append(best)
        tags[best.tag] += 1
        counts[best.article.source] += 1
    return selected
